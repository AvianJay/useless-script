"""音樂模組：Lavalink / NodeLink 播放、工作階段擁有者、互動式播放面板與電台模式。"""
import lava_lyra
import discord
from globalenv import bot, config, on_close_tasks, get_server_config, set_server_config, get_all_server_config_key
from discord.ext import commands
from discord import app_commands
from logger import log
import logging
import asyncio
import itertools
import math
import sys
import time
from typing import Optional, Any, Callable, Awaitable
from collections import deque, OrderedDict
import random
from enum import Enum
import aiohttp
import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from urllib.parse import urlparse, quote
import i18n
from i18n import t
import music_presence

ALLOWED_DOMAINS = [
    "youtube.com",
    "youtu.be",
    "spotify.com",
    "soundcloud.com",
    "bilibili.com",
    "b23.tv",
    "bandcamp.com",
    "twitch.tv",
    "vimeo.com",
]

MUSIC_SAVED_STATE_KEY = "music_saved_queue"
MUSIC_SAVED_STATE_VERSION = 2
RESTORE_START_TIMEOUT_SECONDS = 30
RESTORE_STABILITY_SECONDS = 10

# 工作階段計時
EMPTY_CHANNEL_TIMEOUT_SECONDS = 300   # 語音頻道沒有真人時多久離開
IDLE_TIMEOUT_SECONDS = 180            # 隊列播完後閒置多久離開
OWNER_GRACE_SECONDS = 60              # 擁有者離開後保留擁有權的時間
NOTICE_TTL_SECONDS = 180              # 面板通知顯示多久

# 隊列與播放
MAX_QUEUE_SIZE = 500
HISTORY_LIMIT = 30
MAX_CONSECUTIVE_FAILURES = 3
RADIO_RETRY_DELAYS = (1, 2, 4)
AUTOPLAY_BATCH = 3
VOLUME_STEP = 10
LOAD_TIMEOUT_SECONDS = 20
RECOMMEND_TIMEOUT_SECONDS = 15

# 介面
PANEL_UPDATE_DELAY = 1.0
QUEUE_PAGE_SIZE = 10
UP_NEXT_PREVIEW = 3
SEARCH_RESULT_LIMIT = 10
VIEW_TIMEOUT_SECONDS = 300
PROGRESS_BAR_WIDTH = 18
AUTOCOMPLETE_TIMEOUT = 2.5
AUTOCOMPLETE_CACHE_TTL = 120
AUTOCOMPLETE_CACHE_SIZE = 256

# 歌詞
LRCLIB_BASE_URL = "https://lrclib.net/api"
LRCLIB_CLIENT_NAME = "discord-music-bot"
LYRICS_TIMEOUT_SECONDS = 10
LYRICS_PAGE_CHARS = 1800

# Rich Presence：換歌、seek、暫停後 player.position 要等 Lavalink 下一次回報（約 5 秒）才準，
# 這段時間改用操作當下記下的位置推算
PRESENCE_ANCHOR_TRUST_SECONDS = 6.0

NO_PINGS = discord.AllowedMentions.none()

COLOR_PLAYING = 0x1DB954
COLOR_PAUSED = 0xF1C40F
COLOR_RADIO = 0x3498DB
COLOR_IDLE = 0x95A5A6
COLOR_ADDED = 0x2ECC71
COLOR_INFO = 0x5865F2
COLOR_WARN = 0xE67E22

FILTER_PRESETS = ("off", "bassboost", "nightcore", "vaporwave", "8d", "karaoke", "soft")
FILTER_TAG = "music-preset"
FILTER_LABEL_KEYS = {
    "off": "music.filter.off",
    "bassboost": "music.filter.bassboost",
    "nightcore": "music.filter.nightcore",
    "vaporwave": "music.filter.vaporwave",
    "8d": "music.filter.8d",
    "karaoke": "music.filter.karaoke",
    "soft": "music.filter.soft",
}
FILTER_EMOJIS = {
    "off": "🚫",
    "bassboost": "🔈",
    "nightcore": "🌙",
    "vaporwave": "🌊",
    "8d": "🎧",
    "karaoke": "🎤",
    "soft": "☁️",
}

SOURCE_LABELS = {
    "youtube": "YouTube",
    "ytmusic": "YouTube Music",
    "soundcloud": "SoundCloud",
    "spotify": "Spotify",
    "applemusic": "Apple Music",
    "deezer": "Deezer",
    "bandcamp": "Bandcamp",
    "bilibili": "bilibili",
    "tidal": "TIDAL",
    "twitch": "Twitch",
    "vimeo": "Vimeo",
    "http": "HTTP",
}

PROGRESS_FILLED = "━"
PROGRESS_EMPTY = "─"
PROGRESS_KNOB = "●"

# 歌詞搜尋前，從影片標題移除的雜訊（官方 MV、歌詞版等）
LYRICS_NOISE_RE = re.compile(
    r"[\(\[【（「『][^\)\]】）」』]*?"
    r"(official|music\s*video|lyric|lyrics|audio|video|visuali[sz]er|live|4k|hd|mv|m/v|"
    r"官方|歌詞|動態歌詞|完整版|高音質|字幕)"
    r"[^\)\]】）」』]*[\)\]】）」』]",
    re.IGNORECASE,
)
LYRICS_AUTHOR_NOISE_RE = re.compile(r"\s*(-\s*topic|vevo|official(\s+channel)?|官方頻道)\s*$", re.IGNORECASE)
LRC_TIMESTAMP_RE = re.compile(r"^\s*(\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]\s*)+")

aiohttp.client_reqrep.ClientRequest.DEFAULT_HEADERS["Accept-Encoding"] = "gzip, deflate"


class LoopMode(Enum):
    """循環播放模式"""
    OFF = 0      # 不循環
    TRACK = 1    # 單曲循環
    QUEUE = 2    # 隊列循環


LOOP_ICONS = {
    LoopMode.OFF: "➡️",
    LoopMode.TRACK: "🔂",
    LoopMode.QUEUE: "🔁",
}
LOOP_LABEL_KEYS = {
    LoopMode.OFF: "music.loop.off",
    LoopMode.TRACK: "music.loop.track",
    LoopMode.QUEUE: "music.loop.queue",
}
LOOP_CYCLE = {
    LoopMode.OFF: LoopMode.TRACK,
    LoopMode.TRACK: LoopMode.QUEUE,
    LoopMode.QUEUE: LoopMode.OFF,
}

FINAL_REASON_KEYS = {
    "stopped": "music.final.stopped",
    "empty": "music.final.empty",
    "idle": "music.final.idle",
    "disconnected": "music.final.disconnected",
    "shutdown": "music.final.shutdown",
}


# ========== 格式化小工具 ==========

def _fmt_duration(milliseconds: Any) -> str:
    """毫秒 -> M:SS 或 H:MM:SS"""
    try:
        total = max(0, int(milliseconds or 0)) // 1000
    except (TypeError, ValueError):
        total = 0
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def _truncate(text: Any, limit: int) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


_MD_SPECIAL_RE = re.compile(r"([\\*_~|`\[\]<])")
_MD_LEADING_RE = re.compile(r"^(\s*)([#>\-+]|\d+[.)])")


def _escape(text: Any) -> str:
    """逐字跳脫 Markdown，讓標題能安全放進連結文字與行首。"""
    text = str(text or "").replace("\r", " ").replace("\n", " ")
    text = _MD_SPECIAL_RE.sub(r"\\\1", text)
    return _MD_LEADING_RE.sub(lambda match: match.group(1) + "\\" + match.group(2), text)


def _is_http_url(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(("http://", "https://"))


def _track_length(track: Any) -> int:
    try:
        return max(0, int(getattr(track, "length", 0) or 0))
    except (TypeError, ValueError):
        return 0


def _is_stream(track: Any) -> bool:
    return bool(getattr(track, "is_stream", False))


def _track_title(track: Any, limit: int = 80) -> str:
    title = getattr(track, "title", None) or "Unknown Title"
    return _escape(_truncate(title, limit))


def _plain_title(track: Any, limit: int = 100) -> str:
    """給選單 label、自動完成等不渲染 Markdown 的位置用。"""
    title = str(getattr(track, "title", None) or "Unknown Title").replace("\n", " ")
    return _truncate(title, limit)


def _track_author(track: Any, limit: int = 60) -> str:
    return _escape(_truncate(getattr(track, "author", None) or "", limit))


def _track_link(track: Any, limit: int = 80) -> str:
    title = _track_title(track, limit)
    uri = getattr(track, "uri", None)
    if _is_http_url(uri) and len(uri) <= 512:
        safe_uri = uri.replace("(", "%28").replace(")", "%29").replace(" ", "%20")
        return f"[{title}]({safe_uri})"
    return f"**{title}**"


def _track_key(track: Any) -> str:
    return str(
        getattr(track, "identifier", None)
        or getattr(track, "uri", None)
        or getattr(track, "track_id", None)
        or getattr(track, "title", None)
        or id(track)
    )


def _source_label(track: Any) -> Optional[str]:
    track_type = getattr(track, "track_type", None)
    value = getattr(track_type, "value", track_type)
    if not isinstance(value, str) or not value:
        return None
    if value in ("other", "local"):
        return None
    return SOURCE_LABELS.get(value, value.replace("_", " ").title())


def _media_url(url: Any) -> Optional[str]:
    """Discord 會以 400 拒絕格式不良的媒體網址（空白、非 ASCII、沒有主機），先擋掉。"""
    if not _is_http_url(url) or len(url) > 1024 or not url.isascii():
        return None
    if any(character.isspace() for character in url) or not urlparse(url).netloc:
        return None
    return url


def _artwork(track: Any) -> Optional[str]:
    return _media_url(getattr(track, "thumbnail", None))


def _requester_id(track: Any) -> Optional[int]:
    requester = getattr(track, "requester", None)
    user_id = getattr(requester, "id", None)
    return user_id if isinstance(user_id, int) else None


def _set_requester(track: Any, member: Any) -> None:
    if member is None:
        return
    try:
        track.requester = member
    except AttributeError:
        pass


def _progress_bar(position: int, length: int, width: int = PROGRESS_BAR_WIDTH) -> str:
    if length <= 0:
        return PROGRESS_EMPTY * width
    ratio = max(0.0, min(1.0, position / length))
    knob = min(width - 1, int(round(ratio * (width - 1))))
    return PROGRESS_FILLED * knob + PROGRESS_KNOB + PROGRESS_EMPTY * (width - knob - 1)


def _player_rate(player: Any) -> float:
    try:
        rate = float(getattr(player, "rate", 1.0) or 1.0)
    except (TypeError, ValueError):
        return 1.0
    return rate if rate > 0 else 1.0


def _player_position(player: Any, track: Any) -> int:
    try:
        position = int(getattr(player, "position", 0) or 0)
    except (TypeError, ValueError):
        position = 0
    length = _track_length(track)
    return max(0, min(position, length)) if length else max(0, position)


def _parse_timestamp(text: str) -> Optional[tuple[int, int]]:
    """把 "90"、"1:30"、"1:02:03"、"+15"、"-15" 轉成 (毫秒, 方向)。

    方向 0 = 絕對位置，1 / -1 = 相對目前位置往後 / 往前。
    """
    raw = str(text or "").strip().replace("：", ":")
    if not raw:
        return None
    sign = 0
    if raw[0] in "+-":
        sign = 1 if raw[0] == "+" else -1
        raw = raw[1:].strip()
    parts = raw.split(":")
    if not 1 <= len(parts) <= 3 or not all(part.strip().isdigit() for part in parts):
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds * 1000, sign


def _normalize_reason(reason: Any) -> str:
    """Lavalink v3 用 LOAD_FAILED，v4 用 loadFailed，統一成 loadfailed。"""
    return re.sub(r"[^a-z]", "", str(reason or "").casefold())


def _strip_lrc(text: str) -> str:
    lines = []
    for line in str(text or "").splitlines():
        cleaned = LRC_TIMESTAMP_RE.sub("", line).rstrip()
        lines.append(cleaned)
    return "\n".join(lines).strip()


def _chunk_lines(text: str, limit: int) -> list[str]:
    pages: list[str] = []
    current: list[str] = []
    size = 0
    for line in str(text or "").splitlines():
        line = line[:limit]
        if current and size + len(line) + 1 > limit:
            pages.append("\n".join(current).strip("\n"))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        pages.append("\n".join(current).strip("\n"))
    return [page for page in pages if page.strip()] or [""]


# ========== 資料模型 ==========

class MusicQueue:
    """自定義音樂隊列"""
    def __init__(self):
        self._queue: deque[lava_lyra.Track] = deque()

    def add(self, track: lava_lyra.Track):
        self._queue.append(track)

    def extend(self, tracks):
        self._queue.extend(tracks)

    def add_front(self, track: lava_lyra.Track):
        self._queue.appendleft(track)

    def get(self) -> Optional[lava_lyra.Track]:
        if self._queue:
            return self._queue.popleft()
        return None

    def clear(self):
        self._queue.clear()

    def peek(self, count: int) -> list:
        return list(itertools.islice(self._queue, max(0, count)))

    def remove_at(self, index: int):
        track = self._queue[index]
        del self._queue[index]
        return track

    def insert(self, index: int, track):
        self._queue.insert(index, track)

    def move(self, source: int, target: int):
        track = self.remove_at(source)
        self._queue.insert(target, track)
        return track

    def index_of(self, track) -> int:
        for index, item in enumerate(self._queue):
            if item is track:
                return index
        return -1

    def pop_front(self, count: int) -> list:
        return [self._queue.popleft() for _ in range(min(max(0, count), len(self._queue)))]

    def shuffle(self):
        items = list(self._queue)
        random.shuffle(items)
        self._queue = deque(items)

    def total_length(self) -> int:
        return sum(_track_length(track) for track in self._queue)

    @property
    def is_empty(self) -> bool:
        return len(self._queue) == 0

    def __len__(self) -> int:
        return len(self._queue)

    def __iter__(self):
        return iter(self._queue)

    def __getitem__(self, index):
        return self._queue[index]


@dataclass(frozen=True)
class RadioStation:
    key: str
    display_name: str
    stream_url: str
    source: str
    image: str
    website: str
    genre_key: str = ""
    aliases: tuple[str, ...] = ()  # 文字指令可以用的其他寫法（小寫）


@dataclass
class PendingRestore:
    player: lava_lyra.Player
    track: Optional[lava_lyra.Track]
    channel: Any
    success_message: Optional[str]
    saved_state: Optional[dict[str, Any]] = None
    failed_nodes: set[int] = field(default_factory=set)
    started: bool = False
    error: Optional[str] = None
    timeout_task: Optional[asyncio.Task] = None


@dataclass(eq=False)
class MusicSession:
    """一個伺服器的播放工作階段：擁有者、隊列、歷史、投票與播放面板狀態。"""
    guild_id: int
    owner_id: Optional[int] = None
    owner_since: float = field(default_factory=time.time)
    text_channel: Any = None
    queue: MusicQueue = field(default_factory=MusicQueue)
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY_LIMIT))
    loop_mode: LoopMode = LoopMode.OFF
    radio_station: Optional[str] = None
    radio_recovering: bool = False
    autoplay: bool = False
    locked: bool = False
    filter_preset: str = "off"
    skip_votes: set[int] = field(default_factory=set)
    created_at: float = field(default_factory=time.time)
    tracks_played: int = 0
    consecutive_failures: int = 0
    halted: bool = False
    last_error: Optional[str] = None
    notice: Optional[tuple[str, dict[str, Any]]] = None
    notice_until: float = 0.0
    track_started_at: Optional[float] = None
    idle_deadline: Optional[float] = None
    panel_message_id: Optional[int] = None
    panel_view: Any = None
    panel_repost: bool = False
    panel_dirty: bool = False
    panel_task: Optional[asyncio.Task] = None
    panel_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    idle_task: Optional[asyncio.Task] = None
    owner_task: Optional[asyncio.Task] = None
    closing: bool = False

    def set_notice(self, key: str, **params: Any) -> None:
        self.notice = (key, params)
        self.notice_until = time.time() + NOTICE_TTL_SECONDS

    def active_notice(self) -> Optional[tuple[str, dict[str, Any]]]:
        if self.notice and time.time() < self.notice_until:
            return self.notice
        return None


@dataclass
class Reply:
    """操作結果：斜線指令、文字指令、面板按鈕與網頁 API 共用。"""
    content: Optional[str] = None
    view: Optional[discord.ui.LayoutView] = None
    ok: bool = True
    code: Optional[str] = None
    refresh: bool = False     # 面板需要重新繪製
    notify: bool = False      # 面板按鈕成功時也私訊顯示 content
    private: bool = False     # 成功時也只給操作者看
    data: dict[str, Any] = field(default_factory=dict)


def _fail(code: str, message: str) -> Reply:
    return Reply(content=message, ok=False, code=code)


@dataclass
class Actor:
    """操作者在工作階段中的身分。"""
    member: Any
    in_channel: bool
    is_owner: bool
    is_admin: bool
    is_alone: bool

    @property
    def is_dj(self) -> bool:
        return self.is_owner or self.is_admin or self.is_alone


async def _noop() -> None:
    return None


AckCallback = Callable[[], Awaitable[None]]


# 每個伺服器的播放工作階段
sessions: dict[int, MusicSession] = {}
# 語音頻道沒有真人時的自動離開計時器
leave_timers: dict[int, asyncio.Task] = {}


def get_session(guild_id: int) -> Optional[MusicSession]:
    return sessions.get(guild_id)


def ensure_session(guild_id: int) -> MusicSession:
    session = sessions.get(guild_id)
    if session is None or session.closing:
        session = MusicSession(guild_id=guild_id)
        sessions[guild_id] = session
    return session


def get_queue(guild_id: int) -> MusicQueue:
    """相容舊介面：有工作階段時回傳其隊列，否則回傳不會被保存的空隊列。"""
    session = sessions.get(guild_id)
    return session.queue if session else MusicQueue()


RADIO_STATIONS: dict[str, RadioStation] = {
    "listenmoe": RadioStation(
        key="listenmoe",
        display_name="LISTEN.moe",
        stream_url="https://listen.moe/fallback",
        source="listen.moe",
        image="https://listen.moe/images/android-chrome-512x512.png",
        website="https://listen.moe/",
        genre_key="music.radio.genre.listenmoe",
        aliases=("listen.moe", "listen-moe", "jpop"),
    ),
    "listenmoe-kpop": RadioStation(
        key="listenmoe-kpop",
        display_name="LISTEN.moe KPOP",
        stream_url="https://listen.moe/kpop/fallback",
        source="listen.moe",
        image="https://listen.moe/images/android-chrome-512x512.png",
        website="https://listen.moe/",
        genre_key="music.radio.genre.listenmoe_kpop",
        aliases=("kpop", "listen.moe-kpop", "listen-moe-kpop"),
    ),
    "r-a-dio": RadioStation(
        key="r-a-dio",
        display_name="R/a/dio",
        stream_url="https://relay1.r-a-d.io/main.mp3",
        source="r-a-d.io",
        image="https://r-a-d.io/assets/images/logo_image_small.png",
        website="https://r-a-d.io/",
        genre_key="music.radio.genre.r_a_dio",
        aliases=("radio", "r-a-d.io", "r/a/dio"),
    ),
    "gensokyo": RadioStation(
        key="gensokyo",
        display_name="Gensokyo Radio",
        stream_url="https://stream.gensokyoradio.net/1/",
        source="gensokyoradio.net",
        image="https://cdn.gensokyoradio.net/images/assets/gr-logo-placeholder.png",
        website="https://gensokyoradio.net/",
        genre_key="music.radio.genre.gensokyo",
        aliases=("gensokyoradio", "gensokyo-radio", "touhou"),
    ),
    "nightwave-plaza": RadioStation(
        key="nightwave-plaza",
        display_name="Nightwave Plaza",
        stream_url="https://radio.plaza.one/mp3",
        source="plaza.one",
        image="https://plaza.one/icons/circle.png",
        website="https://plaza.one/",
        genre_key="music.radio.genre.nightwave_plaza",
        aliases=("plaza", "nightwave", "plaza.one"),
    ),
    "lautfm-lofi": RadioStation(
        key="lautfm-lofi",
        display_name="laut.fm Lofi",
        stream_url="https://stream.laut.fm/lofi",
        source="laut.fm",
        image="https://assets.laut.fm/2589a089fedf5732fc8eb21f943aa73f",
        website="https://laut.fm/lofi",
        genre_key="music.radio.genre.lautfm_lofi",
        aliases=("lofi", "lo-fi", "laut.fm"),
    ),
    "radioparadise": RadioStation(
        key="radioparadise",
        display_name="Radio Paradise",
        stream_url="https://stream.radioparadise.com/mp3-192",
        source="radioparadise.com",
        image="https://vsh-smedia.radioparadise.com/uploads/RP_Logo_Flat_HCR_Green_1_18a033c355.png",
        website="https://radioparadise.com/",
        genre_key="music.radio.genre.radioparadise",
        aliases=("rp", "radio-paradise", "paradise"),
    ),
    "radioparadise-mellow": RadioStation(
        key="radioparadise-mellow",
        display_name="Radio Paradise Mellow",
        stream_url="https://stream.radioparadise.com/mellow-192",
        source="radioparadise.com",
        image="https://vsh-smedia.radioparadise.com/uploads/RP_Logo_Flat_HCR_Green_1_18a033c355.png",
        website="https://radioparadise.com/",
        genre_key="music.radio.genre.radioparadise_mellow",
        aliases=("rp-mellow", "mellow", "radio-paradise-mellow"),
    ),
}

# LISTEN.moe 的各頻道用同一套 websocket 協定
LISTEN_MOE_GATEWAYS = {
    "listenmoe": "wss://listen.moe/gateway_v2",
    "listenmoe-kpop": "wss://listen.moe/kpop/gateway_v2",
}

# 沒有推送通道的電台：定時查詢正在播放的 API
RADIO_POLL_DEFAULT_SECONDS = 15
RADIO_POLL_MIN_SECONDS = 5
RADIO_POLL_MAX_SECONDS = 30
RADIO_POLL_TIMEOUT_SECONDS = 15


def resolve_station_key(name: str) -> Optional[str]:
    """文字指令的電台名稱 -> 電台 key；接受 key、把 - 換成 _ 的寫法與別名。"""
    text = (name or "").strip().lower()
    for station in RADIO_STATIONS.values():
        if text in (station.key, station.key.replace("-", "_"), *station.aliases):
            return station.key
    return None


def _number(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


def _iso_from_epoch(seconds: Any) -> Optional[str]:
    value = _number(seconds)
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value else None


def _radio_song(title: Any, artist: Any, **extra: Any) -> Optional[dict[str, Any]]:
    """組成面板與 Rich Presence 共用的電台歌曲資訊；沒有歌名時回傳 None。"""
    title = str(title or "").strip()
    artist = str(artist or "").strip()
    if not title:
        return None
    info: dict[str, Any] = {"title": title, "display": f"{artist} - {title}" if artist else title}
    if artist:
        info["artist"] = artist
    for key, value in extra.items():
        if value not in (None, "", 0):
            info[key] = value
    return info


def _parse_plaza_status(payload: Any) -> Optional[dict[str, Any]]:
    """Nightwave Plaza：https://api.plaza.one/status"""
    if not isinstance(payload, dict) or not isinstance(payload.get("song"), dict):
        return None
    song = payload["song"]
    length = _number(song.get("length"))
    updated_at = _number(payload.get("updated_at"))
    started = updated_at - _number(song.get("position")) if updated_at and length else 0
    return _radio_song(
        song.get("title"),
        song.get("artist"),
        album=str(song.get("album") or "").strip(),
        thumbnail=song.get("artwork_src"),
        duration=int(length * 1000),
        start_time=_iso_from_epoch(started),
        listeners=int(_number(payload.get("listeners"))) if "listeners" in payload else None,
    )


def _parse_gensokyo_status(payload: Any) -> Optional[dict[str, Any]]:
    """Gensokyo Radio：https://gensokyoradio.net/api/station/playing/"""
    if not isinstance(payload, dict) or not isinstance(payload.get("SONGINFO"), dict):
        return None
    song = payload["SONGINFO"]
    times = payload.get("SONGTIMES") if isinstance(payload.get("SONGTIMES"), dict) else {}
    data = payload.get("SONGDATA") if isinstance(payload.get("SONGDATA"), dict) else {}
    misc = payload.get("MISC") if isinstance(payload.get("MISC"), dict) else {}
    server = payload.get("SERVERINFO") if isinstance(payload.get("SERVERINFO"), dict) else {}
    album_art = str(misc.get("ALBUMART") or "").strip()
    album_id = int(_number(data.get("ALBUMID")))
    return _radio_song(
        song.get("TITLE"),
        song.get("ARTIST"),
        album=str(song.get("ALBUM") or "").strip(),
        thumbnail=f"https://cdn.gensokyoradio.net/images/albums/500/{quote(album_art)}" if album_art else None,
        duration=int(_number(times.get("DURATION")) * 1000),
        start_time=_iso_from_epoch(times.get("SONGSTART")),
        listeners=int(_number(server.get("LISTENERS"))) if "LISTENERS" in server else None,
        url=f"https://gensokyoradio.net/music/album/{album_id}/" if album_id else None,
    )


def _parse_radio_paradise_status(payload: Any) -> Optional[dict[str, Any]]:
    """Radio Paradise：https://api.radioparadise.com/api/nowplaying_list_v2022?chan=N&list_num=1"""
    if not isinstance(payload, dict):
        return None
    songs = payload.get("song")
    if isinstance(songs, dict):
        songs = list(songs.values())
    if not isinstance(songs, list) or not songs or not isinstance(songs[0], dict):
        return None
    song = songs[0]
    cover = str(song.get("cover") or "").strip()
    base = str(payload.get("cover_base_url") or "https://img.radioparadise.com/")
    if cover and not cover.startswith(("http://", "https://")):
        cover = f"{base.rstrip('/')}/{cover.lstrip('/')}"
    return _radio_song(
        song.get("title"),
        song.get("artist"),
        album=str(song.get("album") or "").strip(),
        thumbnail=cover or None,
        duration=int(_number(song.get("duration"))),
        start_time=_iso_from_epoch(_number(song.get("play_time")) / 1000),
    )


def _parse_laut_fm_song(payload: Any) -> Optional[dict[str, Any]]:
    """laut.fm：https://api.laut.fm/station/<name>/current_song"""
    if not isinstance(payload, dict):
        return None
    artist = payload.get("artist")
    started = None
    try:
        started = datetime.strptime(str(payload.get("started_at") or ""), "%Y-%m-%d %H:%M:%S %z").isoformat()
    except ValueError:
        pass
    return _radio_song(
        payload.get("title"),
        artist.get("name") if isinstance(artist, dict) else artist,
        album=str(payload.get("album") or "").strip(),
        duration=int(_number(payload.get("length")) * 1000),
        start_time=started,
    )


RADIO_POLLERS: dict[str, tuple[str, Callable[[Any], Optional[dict[str, Any]]]]] = {
    "gensokyo": ("https://gensokyoradio.net/api/station/playing/", _parse_gensokyo_status),
    "nightwave-plaza": ("https://api.plaza.one/status", _parse_plaza_status),
    "lautfm-lofi": ("https://api.laut.fm/station/lofi/current_song", _parse_laut_fm_song),
    "radioparadise": ("https://api.radioparadise.com/api/nowplaying_list_v2022?chan=0&list_num=1", _parse_radio_paradise_status),
    "radioparadise-mellow": ("https://api.radioparadise.com/api/nowplaying_list_v2022?chan=1&list_num=1", _parse_radio_paradise_status),
}


def _radio_poll_delay(info: Optional[dict[str, Any]], now: Optional[float] = None) -> float:
    """下次查詢前等幾秒：知道這首什麼時候結束就在換曲後不久再查，否則固定間隔。"""
    started_ms = music_presence.parse_iso_ms((info or {}).get("start_time"))
    duration_ms = _number((info or {}).get("duration"))
    if not started_ms or not duration_ms:
        return RADIO_POLL_DEFAULT_SECONDS
    remaining = (started_ms + duration_ms) / 1000 - (time.time() if now is None else now)
    if remaining <= 0:
        return RADIO_POLL_MIN_SECONDS  # API 還沒換到下一首
    return min(max(remaining + 2, RADIO_POLL_MIN_SECONDS), RADIO_POLL_MAX_SECONDS)


# ========== 介面元件 ==========

def _make_button(
    *,
    callback=None,
    emoji: Optional[str] = None,
    label: Optional[str] = None,
    style: discord.ButtonStyle = discord.ButtonStyle.secondary,
    disabled: bool = False,
) -> discord.ui.Button:
    button = discord.ui.Button(emoji=emoji, label=label, style=style, disabled=disabled)
    if callback is not None:
        button.callback = callback
    return button


class MusicPanelView(discord.ui.LayoutView):
    """播放面板（Components V2）；狀態改變時整個重建，所以不使用 K()。"""

    def __init__(self, cog: "Music", guild_id: int):
        super().__init__(timeout=None)
        self.cog = cog
        self.guild_id = guild_id

    def action(self, name: str):
        async def callback(interaction: discord.Interaction):
            await self.cog._handle_panel_action(interaction, self, name)
        return callback

    def select_station(self, select: discord.ui.Select):
        async def callback(interaction: discord.Interaction):
            value = select.values[0] if select.values else ""
            await self.cog._handle_panel_action(interaction, self, f"radio:{value}")
        return callback

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        session = get_session(self.guild_id)
        if session is not None and not session.closing and session.panel_view is self:
            return True
        try:
            await interaction.response.send_message(t("music.err.panel_expired"), ephemeral=True)
        except discord.HTTPException:
            pass
        message = getattr(interaction, "message", None)
        if session is None or session.panel_message_id != getattr(message, "id", None):
            self.cog._spawn(self.cog._strip_message_controls(message))
        return False


class _OwnedView(discord.ui.LayoutView):
    """只有開啟者能操作、逾時後移除控制項的檢視。"""

    def __init__(self, *, user_id: int, timeout: float = VIEW_TIMEOUT_SECONDS):
        super().__init__(timeout=timeout)
        self.user_id = user_id
        self.message = None
        self.locale = i18n.current_locale()

    def render(self, *, disabled: bool = False):  # pragma: no cover - 子類別覆寫
        raise NotImplementedError

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if getattr(interaction.user, "id", None) == self.user_id:
            return True
        try:
            await interaction.response.send_message(t("music.err.not_your_view"), ephemeral=True)
        except discord.HTTPException:
            pass
        return False

    async def on_timeout(self) -> None:
        if self.message is None:
            return
        try:
            with i18n.use_locale(self.locale):
                self.render(disabled=True)
            await self.message.edit(view=self, allowed_mentions=NO_PINGS)
        except Exception:
            pass


class MusicQueueView(_OwnedView):
    """可翻頁的隊列檢視，選擇歌曲後可立即播放、插到下一首或移除。"""

    def __init__(self, cog: "Music", guild_id: int, *, user_id: int, page: int = 0):
        super().__init__(user_id=user_id)
        self.cog = cog
        self.guild_id = guild_id
        self.page = page
        self.render()

    def render(self, *, disabled: bool = False):
        self.clear_items()
        self.cog._render_queue_view(self, disabled=disabled)

    async def change_page(self, interaction: discord.Interaction, delta: int):
        self.page += delta
        self.render()
        await interaction.response.edit_message(view=self, allowed_mentions=NO_PINGS)

    async def refresh(self, interaction: discord.Interaction):
        self.render()
        await interaction.response.edit_message(view=self, allowed_mentions=NO_PINGS)

    async def run_op(self, interaction: discord.Interaction, op):
        await interaction.response.defer()
        reply = await op()
        self.render()
        try:
            await interaction.edit_original_response(view=self, allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            pass
        if reply.content:
            await self.cog._followup(interaction, reply, ephemeral=True)

    async def pick_track(self, interaction: discord.Interaction, select: discord.ui.Select):
        session = get_session(self.guild_id)
        raw = select.values[0] if select.values else ""
        index = int(raw) if raw.isdigit() else -1
        if session is None or not 0 <= index < len(session.queue):
            await interaction.response.send_message(t("music.err.track_not_in_queue"), ephemeral=True)
            return
        track = session.queue[index]
        view = QueueTrackView(self.cog, self.guild_id, track, user_id=self.user_id)
        await interaction.response.send_message(view=view, ephemeral=True, allowed_mentions=NO_PINGS)
        try:
            view.message = await interaction.original_response()
        except discord.HTTPException:
            pass
        # 重設選單的選取狀態
        self.render()
        if self.message is not None:
            try:
                await self.message.edit(view=self, allowed_mentions=NO_PINGS)
            except discord.HTTPException:
                pass


class QueueTrackView(_OwnedView):
    """單一隊列歌曲的操作卡片（只給開啟者看）。"""

    def __init__(self, cog: "Music", guild_id: int, track, *, user_id: int):
        super().__init__(user_id=user_id)
        self.cog = cog
        self.guild_id = guild_id
        self.track = track
        self.result: Optional[str] = None
        self.render()

    def render(self, *, disabled: bool = False):
        self.clear_items()
        self.cog._render_track_actions(self, disabled=disabled or self.result is not None)

    async def run(self, interaction: discord.Interaction, kind: str):
        await interaction.response.defer()
        guild = interaction.guild
        member = interaction.user
        if kind == "play":
            reply = await self.cog.op_jump(guild, member, track=self.track)
        elif kind == "next":
            reply = await self.cog.op_move(guild, member, track=self.track, target=1)
        else:
            reply = await self.cog.op_remove(guild, member, track=self.track)
        if reply.ok:
            self.result = reply.content
            self.render()
            try:
                await interaction.edit_original_response(view=self, allowed_mentions=NO_PINGS)
            except discord.HTTPException:
                pass
            self.stop()
        else:
            await self.cog._followup(interaction, reply, ephemeral=True)


class MusicSearchView(_OwnedView):
    """搜尋結果選擇器（只給搜尋者看），選好的歌曲以公開卡片宣告。"""

    def __init__(self, cog: "Music", guild_id: int, *, user_id: int, query: str, tracks: list, node, text_channel):
        super().__init__(user_id=user_id)
        self.cog = cog
        self.guild_id = guild_id
        self.query = query
        self.tracks = tracks
        self.node = node
        self.text_channel = text_channel
        self.result: Optional[str] = None
        self.render()

    def render(self, *, disabled: bool = False):
        self.clear_items()
        self.cog._render_search_view(self, disabled=disabled or self.result is not None)

    async def pick(self, interaction: discord.Interaction, select: discord.ui.Select):
        indexes = sorted({int(value) for value in select.values if value.isdigit()})
        chosen = [self.tracks[index] for index in indexes if 0 <= index < len(self.tracks)]
        if not chosen:
            await interaction.response.send_message(t("music.err.no_results", query=self.query), ephemeral=True)
            return
        await interaction.response.defer()
        reply = await self.cog._enqueue_tracks(
            interaction.guild,
            interaction.user,
            self.text_channel or interaction.channel,
            chosen,
            node=self.node,
        )
        if not reply.ok:
            await self.cog._followup(interaction, reply, ephemeral=True)
            return
        self.result = t("music.search.done", count=len(chosen))
        self.render()
        try:
            await interaction.edit_original_response(view=self, allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            pass
        self.stop()
        await self.cog._followup(interaction, reply, ephemeral=False)

    async def cancel(self, interaction: discord.Interaction):
        self.result = t("music.search.cancelled")
        self.render()
        await interaction.response.edit_message(view=self, allowed_mentions=NO_PINGS)
        self.stop()


class MusicLyricsView(_OwnedView):
    """分頁顯示歌詞。"""

    def __init__(self, cog: "Music", *, user_id: int, lyrics: dict[str, Any]):
        super().__init__(user_id=user_id)
        self.cog = cog
        self.lyrics = lyrics
        self.pages = _chunk_lines(lyrics.get("text") or "", LYRICS_PAGE_CHARS)
        self.page = 0
        self.render()

    def render(self, *, disabled: bool = False):
        self.clear_items()
        self.cog._render_lyrics_view(self, disabled=disabled)

    async def change_page(self, interaction: discord.Interaction, delta: int):
        self.page = max(0, min(len(self.pages) - 1, self.page + delta))
        self.render()
        await interaction.response.edit_message(view=self, allowed_mentions=NO_PINGS)


class FilterPickerView(_OwnedView):
    """音效預設選擇器。"""

    def __init__(self, cog: "Music", guild_id: int, *, user_id: int, current: str):
        super().__init__(user_id=user_id)
        self.cog = cog
        self.guild_id = guild_id
        self.current = current
        self.result: Optional[str] = None
        self.render()

    def render(self, *, disabled: bool = False):
        self.clear_items()
        container = discord.ui.Container(accent_colour=COLOR_INFO)
        title = t("music.filter.picker_title")
        hint = t("music.filter.picker_hint")
        container.add_item(discord.ui.TextDisplay(f"### 🎛️ {title}\n-# {hint}"))
        if self.result:
            container.add_item(discord.ui.TextDisplay(self.result))
        elif not disabled:
            select = discord.ui.Select(
                placeholder=t("music.filter.picker_placeholder"),
                options=[
                    discord.SelectOption(
                        label=t(FILTER_LABEL_KEYS[preset]),
                        value=preset,
                        emoji=FILTER_EMOJIS.get(preset),
                        default=preset == self.current,
                    )
                    for preset in FILTER_PRESETS
                ],
            )

            async def on_select(interaction: discord.Interaction):
                preset = select.values[0] if select.values else "off"
                await interaction.response.defer()
                reply = await self.cog.op_filter(interaction.guild, interaction.user, preset)
                if not reply.ok:
                    await self.cog._followup(interaction, reply, ephemeral=True)
                    return
                self.result = reply.content
                self.render()
                try:
                    await interaction.edit_original_response(view=self, allowed_mentions=NO_PINGS)
                except discord.HTTPException:
                    pass
                self.stop()

            select.callback = on_select
            container.add_item(discord.ui.ActionRow(select))
        self.add_item(container)


class OwnerTransferView(_OwnedView):
    """選擇新的工作階段擁有者。"""

    def __init__(self, cog: "Music", guild_id: int, *, user_id: int):
        super().__init__(user_id=user_id)
        self.cog = cog
        self.guild_id = guild_id
        self.result: Optional[str] = None
        self.render()

    def render(self, *, disabled: bool = False):
        self.clear_items()
        container = discord.ui.Container(accent_colour=COLOR_INFO)
        title = t("music.session.transfer_title")
        hint = t("music.session.transfer_hint")
        container.add_item(discord.ui.TextDisplay(f"### 🤝 {title}\n-# {hint}"))
        if self.result:
            container.add_item(discord.ui.TextDisplay(self.result))
        elif not disabled:
            select = discord.ui.UserSelect(placeholder=t("music.session.transfer_placeholder"), min_values=1, max_values=1)

            async def on_select(interaction: discord.Interaction):
                target = select.values[0] if select.values else None
                await interaction.response.defer()
                reply = await self.cog.op_transfer(interaction.guild, interaction.user, target)
                if not reply.ok:
                    await self.cog._followup(interaction, reply, ephemeral=True)
                    return
                self.result = reply.content
                self.render()
                try:
                    await interaction.edit_original_response(view=self, allowed_mentions=NO_PINGS)
                except discord.HTTPException:
                    pass
                self.stop()

            select.callback = on_select
            container.add_item(discord.ui.ActionRow(select))
        self.add_item(container)


@app_commands.allowed_installs(guilds=True, users=False)
@app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
class Music(commands.GroupCog,
            group_name=app_commands.locale_str("music", i18n_key="cmd.music.music.root.name"),
            group_description=app_commands.locale_str("Music commands", i18n_key="cmd.music.music.root.desc")):
    session_group = app_commands.Group(
        name=app_commands.locale_str("session", i18n_key="cmd.music.music.session.root.name"),
        description=app_commands.locale_str("Manage the music session and its owner", i18n_key="cmd.music.music.session.root.desc"),
    )

    # Expose the loaded cog's sessions without importing/registering this module again.
    get_session = staticmethod(get_session)

    def __init__(self, bot):
        super().__init__()
        self.bot = bot
        self.node_names: dict[str, str] = {}  # identifier -> display name
        self._nodes_initialized = False
        self._http_session: Optional[aiohttp.ClientSession] = None
        self._radio_tasks: dict[str, asyncio.Task] = {}
        self._latest_radio_info: dict[str, dict[str, Any]] = {}
        self._radio_info_events: dict[str, asyncio.Event] = {
            station_key: asyncio.Event() for station_key in RADIO_STATIONS
        }
        self._radio_last_announced: dict[int, str] = {}
        self._notification_tasks: set[asyncio.Task] = set()
        self._restore_task: Optional[asyncio.Task] = None
        self._pending_restores: dict[int, PendingRestore] = {}
        self._restore_started = False
        self._shutdown_started = False
        self._locks: dict[int, asyncio.Lock] = {}
        self._autocomplete_cache: OrderedDict[str, tuple[float, list]] = OrderedDict()
        # (歌曲物件, 位置毫秒, time.monotonic(), 是否暫停)
        self._presence_anchors: dict[int, tuple[Any, int, float, bool]] = {}
        self._presence = music_presence.PresenceManager(
            bot=bot,
            config=config,
            snapshot_provider=self._presence_snapshot,
            guild_ids_provider=lambda: tuple(sessions),
            channel_provider=self._presence_channel,
        )
        music_presence.set_manager(self._presence)

    # ========== 共用小工具 ==========

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._notification_tasks.add(task)
        task.add_done_callback(self._notification_tasks.discard)
        return task

    def _lock_for(self, guild_id: int) -> asyncio.Lock:
        lock = self._locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[guild_id] = lock
        return lock

    @staticmethod
    def _current_playback(guild, player, session: MusicSession) -> bool:
        """An event/operation captured before a wait must still own this guild's player."""
        return (
            get_session(guild.id) is session and not session.closing
            and getattr(guild, "voice_client", player) is player
        )

    @staticmethod
    def _guild_locale(guild_id: int):
        """伺服器共用的產物（播放面板、離開通知）一律用伺服器語言。"""
        try:
            locale = i18n.resolve_locale(guild_id=guild_id)
        except Exception:
            locale = i18n.current_locale()
        return i18n.use_locale(locale)

    def _bot_user_id(self) -> Optional[int]:
        user_id = getattr(getattr(self.bot, "user", None), "id", None)
        return user_id if isinstance(user_id, int) else None

    def _emit_explore_update(self, guild_id: int) -> None:
        """通知 Explore 網頁更新音樂狀態；只在 Explore 已載入時才通知，不主動 import。"""
        explore = sys.modules.get("Explore")
        emit = getattr(explore, "_emit_music_update", None) if explore else None
        if emit is None:
            return
        try:
            self._spawn(emit(guild_id))
        except Exception:
            pass

    # ========== Rich Presence（實驗性，見 music_presence.py） ==========
    # 這裡只擷取播放狀態交給 music_presence；掛鉤都是同步的，不會在伺服器鎖內等待網路，
    # 任何錯誤都吞掉，不影響播放。

    def _presence_ready(self) -> bool:
        try:
            return self._presence.ready()
        except Exception:
            return False

    def _presence_anchor(self, guild_id: int, track, position: Any = 0, *, paused: bool = False) -> None:
        if track is None:
            self._presence_anchors.pop(guild_id, None)
            return
        try:
            position = max(0, int(position or 0))
        except (TypeError, ValueError):
            position = 0
        self._presence_anchors[guild_id] = (track, position, time.monotonic(), paused)

    def _presence_position(self, guild_id: int, player, track, *, paused: bool) -> int:
        """目前播放位置；剛換歌、seek 或暫停時優先用操作當下記下的位置。"""
        anchor = self._presence_anchors.get(guild_id)
        if anchor is not None and anchor[0] is track:
            _, position, anchored_at, anchor_paused = anchor
            length = _track_length(track)
            if paused and anchor_paused:
                return min(position, length) if length else position
            age = time.monotonic() - anchored_at
            if not paused and not anchor_paused and age < PRESENCE_ANCHOR_TRUST_SECONDS:
                estimate = int(position + age * 1000 * _player_rate(player))
                return min(estimate, length) if length else estimate
        return _player_position(player, track)

    def _presence_snapshot(self, guild_id: int, *, channel=None) -> Optional["music_presence.PlaybackSnapshot"]:
        guild = self.bot.get_guild(guild_id)
        session = get_session(guild_id)
        player = getattr(guild, "voice_client", None) if guild is not None else None
        if session is None or session.closing or player is None:
            return None
        voice_channel = channel if channel is not None else getattr(player, "channel", None)
        if voice_channel is None:
            return None
        listeners = frozenset(self._listener_ids(voice_channel))
        snapshot_cls = music_presence.PlaybackSnapshot
        station = self._get_station(session.radio_station)
        track = getattr(player, "current", None)
        if track is None:
            return snapshot_cls(guild_id=guild_id, listeners=listeners)
        paused = bool(getattr(player, "is_paused", False))
        state = music_presence.STATE_PAUSED if paused else music_presence.STATE_PLAYING
        if station is not None:
            info = self._get_radio_info(station.key)
            try:
                duration = max(0, int(info.get("duration") or 0))
            except (TypeError, ValueError):
                duration = 0
            return snapshot_cls(
                guild_id=guild_id,
                listeners=listeners,
                state=state,
                title=str(info.get("title") or info.get("display") or ""),
                artist=str(info.get("artist") or ""),
                album=str(info.get("album") or ""),
                url=info.get("url") or station.website,
                artwork=_media_url(info.get("thumbnail")) or _media_url(station.image),
                station=station.display_name,
                length_ms=duration,
                radio_started_at_ms=music_presence.parse_iso_ms(info.get("start_time")),
                is_stream=True,
            )
        # _track_title / _track_author 會跳脫 Markdown（給訊息用），活動文字要用純文字版本
        return snapshot_cls(
            guild_id=guild_id,
            listeners=listeners,
            state=state,
            title=_plain_title(track, music_presence.ACTIVITY_TEXT_LIMIT),
            artist=str(getattr(track, "author", None) or ""),
            url=getattr(track, "uri", None),
            artwork=_artwork(track),
            source=_source_label(track),
            length_ms=_track_length(track),
            position_ms=self._presence_position(guild_id, player, track, paused=paused),
            rate=_player_rate(player),
            is_stream=_is_stream(track),
        )

    def _presence_channel(self, guild_id: int):
        """沒有互動可回覆時（例如有人加入語音頻道），提示與通知改發在這個工作階段的音樂頻道。"""
        guild = self.bot.get_guild(guild_id)
        session = get_session(guild_id)
        if guild is None or session is None or session.closing:
            return None
        channel = session.text_channel
        return channel if self._can_post(channel, guild) else None

    def _presence_sync(self, guild_id: int, *, channel=None, settle: bool = False) -> None:
        if not self._presence_ready():
            return
        try:
            snapshot = self._presence_snapshot(guild_id, channel=channel)
            self._presence.update_guild(guild_id, snapshot, settle=settle)
        except Exception as e:
            log(f"Rich Presence sync failed: {type(e).__name__}: {e}", level=logging.WARNING, module_name="Music")

    def _presence_offer_intro(self, guild_id: int, user_ids=None) -> None:
        if not self._presence_ready():
            return
        try:
            self._presence.offer_intro(guild_id, user_ids)
        except Exception as e:
            log(f"Rich Presence introduction failed: {type(e).__name__}: {e}", level=logging.WARNING, module_name="Music")

    def _presence_note_voice(self, member, after) -> None:
        if getattr(member, "bot", False) or not self._presence_ready():
            return
        try:
            self._presence.note_voice_state(member.id, member.guild.id, getattr(after, "channel", None) is not None)
        except Exception as e:
            log(f"Rich Presence voice tracking failed: {type(e).__name__}: {e}", level=logging.WARNING, module_name="Music")

    async def _presence_after_interaction(self, interaction: discord.Interaction) -> None:
        """斜線指令之後：同步狀態，第一次收聽的人直接收到私人的介紹（不在頻道洗版）。"""
        guild = getattr(interaction, "guild", None)
        if guild is None or not self._presence_ready():
            return
        try:
            self._presence_sync(guild.id)
            await self._presence.offer_intro_ephemeral(interaction)
        except Exception as e:
            log(f"Rich Presence introduction failed: {type(e).__name__}: {e}", level=logging.WARNING, module_name="Music")

    async def _presence_shutdown(self) -> None:
        try:
            await self._presence.shutdown()
        except Exception as e:
            log(f"Rich Presence shutdown failed: {type(e).__name__}: {e}", level=logging.WARNING, module_name="Music")

    # ========== 播放狀態保存與還原 ==========

    @staticmethod
    def _serialize_track(track: Optional[lava_lyra.Track], *, position_ms: Optional[int] = None) -> Optional[dict[str, Any]]:
        if not track:
            return None

        descriptor = {
            "encoded": getattr(track, "track_id", None),
            "uri": getattr(track, "uri", None),
        }
        if position_ms is not None:
            descriptor["position_ms"] = max(0, int(position_ms))
        requester_id = _requester_id(track)
        if requester_id is not None:
            descriptor["requester_id"] = requester_id

        if not descriptor["encoded"] and not descriptor["uri"]:
            return None
        return descriptor

    @staticmethod
    def _saved_track_descriptors(saved: dict[str, Any]) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
        """Return current/queue descriptors for both v2 and legacy snapshots."""
        if saved.get("version") == MUSIC_SAVED_STATE_VERSION:
            current = saved.get("current")
            if not isinstance(current, dict):
                current = None
            raw_queue = saved.get("queue")
            queue = [item for item in raw_queue if isinstance(item, dict)] if isinstance(raw_queue, list) else []
            return current, queue

        raw_uris = saved.get("uris")
        uris = [uri for uri in raw_uris if isinstance(uri, str) and uri] if isinstance(raw_uris, list) else []
        if not uris:
            return None, []
        return {"uri": uris[0], "position_ms": 0}, [{"uri": uri} for uri in uris[1:]]

    def _build_music_snapshot(self, guild: discord.Guild, player: lava_lyra.Player) -> Optional[dict[str, Any]]:
        voice_channel = getattr(player, "channel", None)
        if not voice_channel:
            return None

        session = get_session(guild.id)
        radio_station = session.radio_station if session else None
        queue = session.queue if session else MusicQueue()
        current = None
        queued_tracks: list[dict[str, Any]] = []

        if not radio_station:
            try:
                position_ms = int(player.position) if player.current else 0
            except (TypeError, ValueError, AttributeError):
                position_ms = 0
            current = self._serialize_track(player.current, position_ms=position_ms)
            queued_tracks = [
                descriptor
                for track in queue
                if (descriptor := self._serialize_track(track)) is not None
            ]
            if not current and not queued_tracks:
                return None

        text_channel = session.text_channel if session else None
        loop_mode = session.loop_mode if session else LoopMode.OFF
        return {
            "version": MUSIC_SAVED_STATE_VERSION,
            "mode": "radio" if radio_station else "track",
            "voice_channel_id": voice_channel.id,
            "text_channel_id": getattr(text_channel, "id", None),
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "current": current,
            "queue": queued_tracks,
            "volume": max(0, min(100, int(getattr(player, "volume", 100)))),
            "paused": bool(getattr(player, "is_paused", False)),
            "loop_mode": loop_mode.value,
            "radio_station": radio_station,
            "owner_id": session.owner_id if session else None,
            "autoplay": bool(session.autoplay) if session else False,
            "locked": bool(session.locked) if session else False,
            "filter": session.filter_preset if session else "off",
        }

    @staticmethod
    def _apply_saved_settings(session: MusicSession, saved: dict[str, Any], voice_channel, *, keep_owner: bool = False) -> None:
        """套用快照裡的工作階段設定；擁有者只有仍在語音頻道裡才保留。"""
        if not keep_owner:
            owner_id = saved.get("owner_id")
            present = {
                getattr(member, "id", None)
                for member in getattr(voice_channel, "members", []) or []
                if not getattr(member, "bot", False)
            }
            session.owner_id = owner_id if isinstance(owner_id, int) and owner_id in present else None
            session.owner_since = time.time()
        session.autoplay = bool(saved.get("autoplay", False))
        session.locked = bool(saved.get("locked", False))
        preset = saved.get("filter")
        session.filter_preset = preset if preset in FILTER_PRESETS else "off"

    @staticmethod
    def _restore_requester(guild, track, descriptor: dict[str, Any]) -> None:
        requester_id = descriptor.get("requester_id")
        if not isinstance(requester_id, int) or track is None:
            return
        getter = getattr(guild, "get_member", None)
        member = None
        if callable(getter):
            try:
                member = getter(requester_id)
            except Exception:
                member = None
        _set_requester(track, member or discord.Object(id=requester_id))

    @staticmethod
    def _voice_restore_error(guild: discord.Guild, channel: discord.abc.Connectable) -> Optional[str]:
        if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            return t("music.err.voice_type_unsupported")

        bot_member = guild.me
        if not bot_member:
            return t("music.err.no_bot_member_data")

        permissions = channel.permissions_for(bot_member)
        missing = [
            name
            for name in ("view_channel", "connect", "speak")
            if not getattr(permissions, name, False)
        ]
        if missing:
            return t("music.err.missing_voice_permissions", missing=", ".join(missing))

        user_limit = int(getattr(channel, "user_limit", 0) or 0)
        if user_limit and len(getattr(channel, "members", [])) >= user_limit and not getattr(permissions, "move_members", False):
            return t("music.err.voice_channel_full")

        if isinstance(channel, discord.StageChannel) and not getattr(permissions, "mute_members", False):
            return t("music.err.stage_needs_mute_permission")
        return None

    async def _resolve_restore_text_channel(self, guild: discord.Guild, channel_id: Any):
        try:
            channel_id = int(channel_id)
        except (TypeError, ValueError):
            return None

        channel = self.bot.get_channel(channel_id)
        if channel is None:
            get_channel_or_thread = getattr(guild, "get_channel_or_thread", None)
            channel = get_channel_or_thread(channel_id) if get_channel_or_thread else guild.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.DiscordException, AttributeError):
                return None

        if getattr(getattr(channel, "guild", None), "id", guild.id) != guild.id or not hasattr(channel, "send"):
            return None

        try:
            permissions = channel.permissions_for(guild.me)
            can_send = getattr(permissions, "send_messages_in_threads", False) if isinstance(channel, discord.Thread) else getattr(permissions, "send_messages", False)
            if not getattr(permissions, "view_channel", False) or not can_send:
                return None
        except (AttributeError, TypeError):
            return None
        return channel

    async def _load_saved_track(self, source, descriptor: dict[str, Any], *, prefer_uri: bool = False) -> lava_lyra.Track:
        encoded = descriptor.get("encoded")
        uri = descriptor.get("uri")
        encoded_error: Optional[Exception] = None
        uri_error: Optional[Exception] = None

        async def load_uri():
            results = await source.get_tracks(uri)
            if results:
                return results.tracks[0] if isinstance(results, lava_lyra.Playlist) else results[0]
            return None

        if prefer_uri and uri:
            try:
                if track := await load_uri():
                    return track
            except Exception as e:
                uri_error = e

        if encoded:
            node = getattr(source, "node", source)
            try:
                return await node.build_track(encoded)
            except Exception as e:
                encoded_error = e

        if uri and not prefer_uri:
            try:
                if track := await load_uri():
                    return track
            except Exception as e:
                uri_error = e

        if encoded_error and uri_error:
            raise RuntimeError(t("music.err.saved_track_load_failed_both", uri=uri)) from uri_error
        if encoded_error:
            raise RuntimeError(t("music.err.saved_track_decode_failed")) from encoded_error
        if uri_error:
            raise uri_error
        raise RuntimeError(t("music.err.saved_track_missing_data"))

    async def _send_restore_status(self, channel, message: str, guild: discord.Guild, *, level: int = logging.INFO):
        log(message, level=level, module_name="Music", guild=guild)
        if not channel:
            return
        try:
            await channel.send(message)
        except Exception as e:
            log(f"Failed to send music restore notification: {e}", level=logging.WARNING, module_name="Music", guild=guild)

    @staticmethod
    def _select_restore_node(failed_nodes: Optional[set[int]] = None):
        failed_nodes = failed_nodes or set()
        if not failed_nodes:
            return lava_lyra.NodePool.get_node()
        available = [
            node
            for node in lava_lyra.NodePool._nodes.values()
            if getattr(node, "_available", False) and id(node) not in failed_nodes
        ]
        return random.choice(available) if available else None

    def _cancel_pending_restore(self, guild_id: int) -> Optional[PendingRestore]:
        pending = self._pending_restores.pop(guild_id, None)
        if pending and pending.timeout_task and pending.timeout_task is not asyncio.current_task():
            pending.timeout_task.cancel()
        return pending

    def _arm_restore_confirmation(
        self,
        guild: discord.Guild,
        player: lava_lyra.Player,
        track: Optional[lava_lyra.Track],
        channel,
        *,
        success_message: Optional[str] = None,
        saved_state: Optional[dict[str, Any]] = None,
        failed_nodes: Optional[set[int]] = None,
    ) -> PendingRestore:
        self._cancel_pending_restore(guild.id)
        pending = PendingRestore(
            player=player,
            track=track,
            channel=channel,
            success_message=success_message,
            saved_state=saved_state,
            failed_nodes=set(failed_nodes or ()),
        )
        self._pending_restores[guild.id] = pending
        return pending

    def _start_restore_confirmation_timeout(self, guild: discord.Guild, pending: PendingRestore):
        if self._pending_restores.get(guild.id) is not pending:
            return
        pending.timeout_task = asyncio.create_task(self._restore_confirmation_timeout(guild, pending))

    async def _restore_confirmation_timeout(self, guild: discord.Guild, pending: PendingRestore):
        try:
            await asyncio.sleep(RESTORE_START_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            return

        if self._pending_restores.get(guild.id) is not pending:
            return
        async with i18n.guild_scope(guild.id):
            pending.error = pending.error or t("music.err.restore_start_timeout")
            await self._fail_pending_restore(pending.player)

    async def _restore_stability_confirmation(self, guild: discord.Guild, pending: PendingRestore):
        try:
            await asyncio.sleep(RESTORE_STABILITY_SECONDS)
        except asyncio.CancelledError:
            return

        if self._pending_restores.get(guild.id) is not pending:
            return
        self._pending_restores.pop(guild.id, None)
        async with i18n.guild_scope(guild.id):
            if not set_server_config(guild.id, MUSIC_SAVED_STATE_KEY, None):
                await self._send_restore_status(
                    pending.channel,
                    t("music.err.restore_failed", error=t("music.err.clear_restored_state_failed")),
                    guild,
                    level=logging.WARNING,
                )
                return
            if pending.success_message:
                await self._send_restore_status(pending.channel, pending.success_message, guild)

    async def _confirm_restore_started(self, player: lava_lyra.Player, track: Optional[lava_lyra.Track]):
        guild = player.guild
        pending = self._pending_restores.get(guild.id)
        if not pending or pending.player is not player:
            return
        if pending.track is not None and track is not pending.track:
            if getattr(track, "track_id", None) != getattr(pending.track, "track_id", None):
                return

        if pending.started:
            return
        pending.started = True
        if pending.timeout_task and pending.timeout_task is not asyncio.current_task():
            pending.timeout_task.cancel()
        pending.timeout_task = asyncio.create_task(self._restore_stability_confirmation(guild, pending))

    async def _fail_pending_restore(self, player: lava_lyra.Player):
        guild = player.guild
        pending = self._pending_restores.get(guild.id)
        if not pending or pending.player is not player:
            return False

        self._cancel_pending_restore(guild.id)
        if getattr(guild, "voice_client", player) is not player:
            return True  # This restore was superseded. Never tear down its replacement.
        session = get_session(guild.id)
        if session is not None:
            # 先標記關閉：TrackException 與 TrackEnd(loadFailed) 會在不同 task 裡先後抵達，
            # 下面 await stop() 的期間 TrackEnd 不能再把這個要銷毀的播放器推進到下一首
            session.closing = True
        error = pending.error or t("music.err.restore_track_load_failed")
        failed_nodes = set(pending.failed_nodes)
        player_node = getattr(player, "node", None)
        if player_node is not None:
            failed_nodes.add(id(player_node))
        await self._discard_restore_player(guild.id, player)

        next_node = self._select_restore_node(failed_nodes) if pending.saved_state else None
        if next_node is not None:
            await self._send_restore_status(
                pending.channel,
                t("music.msg.restore_retrying_node"),
                guild,
                level=logging.WARNING,
            )
            await self._restore_saved_session_impl(
                guild,
                pending.saved_state,
                restore_node=next_node,
                failed_nodes=failed_nodes,
            )
            return True

        await self._send_restore_status(
            pending.channel,
            t("music.err.restore_failed", error=error),
            guild,
            level=logging.WARNING,
        )
        return True

    async def _discard_restore_player(self, guild_id: int, player: Optional[lava_lyra.Player]):
        if player:
            try:
                await player.stop()
            except Exception:
                pass
            try:
                await player.destroy()
            except Exception:
                pass
            guild = getattr(player, "guild", None)
            active = getattr(guild, "voice_client", None) if guild is not None else None
            if active is not None and active is not player:
                return  # 別的播放器已經接手（例如改用其他節點重試），不要拆掉它的工作階段
        await self._cleanup_player(guild_id)

    async def _restore_saved_session(self, guild: discord.Guild, saved: dict[str, Any]) -> bool:
        async with i18n.guild_scope(guild.id):
            return await self._restore_saved_session_impl(guild, saved)

    async def _restore_saved_session_impl(
        self,
        guild: discord.Guild,
        saved: dict[str, Any],
        *,
        restore_node=None,
        failed_nodes: Optional[set[int]] = None,
    ) -> bool:
        text_channel = await self._resolve_restore_text_channel(guild, saved.get("text_channel_id"))
        voice_channel = guild.get_channel(saved.get("voice_channel_id"))
        if voice_channel is None:
            await self._send_restore_status(text_channel, t("music.err.restore_voice_channel_gone"), guild, level=logging.WARNING)
            return False

        permission_error = self._voice_restore_error(guild, voice_channel)
        if permission_error:
            await self._send_restore_status(text_channel, t("music.err.restore_voice_permission", reason=permission_error), guild, level=logging.WARNING)
            return False

        if guild.voice_client:
            await self._send_restore_status(text_channel, t("music.err.restore_already_connected"), guild, level=logging.WARNING)
            return False

        mode = saved.get("mode", "track")
        loaded_current = None
        loaded_queue: list[lava_lyra.Track] = []
        failed_nodes = set(failed_nodes or ())
        current_descriptor, queue_descriptors = self._saved_track_descriptors(saved)

        try:
            if restore_node is None:
                restore_node = self._select_restore_node(failed_nodes)
            if mode == "track":
                if not current_descriptor and not queue_descriptors:
                    raise RuntimeError(t("music.err.saved_state_no_tracks"))
                if current_descriptor:
                    loaded_current = await self._load_saved_track(restore_node, current_descriptor, prefer_uri=True)
                    self._restore_requester(guild, loaded_current, current_descriptor)
                for descriptor in queue_descriptors:
                    track = await self._load_saved_track(restore_node, descriptor, prefer_uri=True)
                    self._restore_requester(guild, track, descriptor)
                    loaded_queue.append(track)
            elif mode == "radio":
                if saved.get("radio_station") not in RADIO_STATIONS:
                    raise RuntimeError(t("music.err.saved_radio_missing"))
            else:
                raise RuntimeError(t("music.err.restore_unsupported_mode_raw", mode=mode))
        except Exception as e:
            await self._send_restore_status(text_channel, t("music.err.restore_preload_failed", error=str(e)), guild, level=logging.WARNING)
            return False

        player: Optional[lava_lyra.Player] = None
        try:
            async with self._lock_for(guild.id):
                if guild.voice_client:
                    # 預載歌曲可能要好幾秒；這段期間有人先開始播放了就放棄，不接管也不拆掉對方的工作階段
                    await self._send_restore_status(text_channel, t("music.err.restore_already_connected"), guild, level=logging.WARNING)
                    return False
                player_cls = partial(lava_lyra.Player, node=restore_node) if restore_node else lava_lyra.Player
                player = await voice_channel.connect(cls=player_cls, self_deaf=True)
                if isinstance(voice_channel, discord.StageChannel):
                    await guild.me.edit(suppress=False)

                session = self._create_session(guild, text_channel=text_channel)
                self._apply_saved_settings(session, saved, voice_channel)

                volume = max(0, min(100, int(saved.get("volume", 100))))
                await player.set_volume(volume)

                if mode == "radio":
                    station = RADIO_STATIONS[saved["radio_station"]]
                    pending = self._arm_restore_confirmation(
                        guild,
                        player,
                        None,
                        text_channel,
                        success_message=t("music.msg.restore_auto_done"),
                        saved_state=saved,
                        failed_nodes=failed_nodes,
                    )
                    await self._activate_radio_mode(guild, text_channel, player, station)
                    self._start_restore_confirmation_timeout(guild, pending)
                    if saved.get("paused"):
                        await player.set_pause(True)
                else:
                    try:
                        session.loop_mode = LoopMode(int(saved.get("loop_mode", LoopMode.OFF.value)))
                    except (TypeError, ValueError):
                        session.loop_mode = LoopMode.OFF

                    queue = session.queue
                    queue.clear()
                    start_position = 0
                    track_to_play = loaded_current
                    if track_to_play and current_descriptor:
                        saved_position = max(0, int(current_descriptor.get("position_ms", 0) or 0))
                        length = int(getattr(track_to_play, "length", 0) or 0)
                        if length > 0 and saved_position >= length:
                            track_to_play = None
                        elif getattr(track_to_play, "is_seekable", False):
                            start_position = saved_position

                    remaining_tracks = list(loaded_queue)
                    if track_to_play is None and remaining_tracks:
                        track_to_play = remaining_tracks.pop(0)
                    if track_to_play is None:
                        if not set_server_config(guild.id, MUSIC_SAVED_STATE_KEY, None):
                            raise RuntimeError(t("music.err.clear_played_state_failed"))
                        await self._discard_restore_player(guild.id, player)
                        await self._send_restore_status(text_channel, t("music.msg.restore_played_out"), guild)
                        return True

                    for track in remaining_tracks:
                        queue.add(track)
                    pending = self._arm_restore_confirmation(
                        guild,
                        player,
                        track_to_play,
                        text_channel,
                        success_message=t("music.msg.restore_auto_done"),
                        saved_state=saved,
                        failed_nodes=failed_nodes,
                    )
                    await player.play(track_to_play, start=start_position)
                    session.track_started_at = time.time()
                    self._presence_anchor(guild.id, track_to_play, start_position)
                    self._start_restore_confirmation_timeout(guild, pending)
                    if saved.get("paused"):
                        await player.set_pause(True)

                if session.filter_preset != "off":
                    try:
                        await self._apply_filter_preset(player, session.filter_preset)
                    except Exception as e:
                        # 音效套用失敗不影響還原本身，改回無音效即可
                        log(f"Failed to re-apply the saved filter: {e}", level=logging.WARNING, module_name="Music", guild=guild)
                        session.filter_preset = "off"
                self._start_empty_channel_timer(guild, player)
                return True
        except Exception as e:
            self._cancel_pending_restore(guild.id)
            if player is not None:
                await self._discard_restore_player(guild.id, player)
            await self._send_restore_status(text_channel, t("music.err.restore_failed", error=str(e)), guild, level=logging.WARNING)
            return False

    async def _restore_saved_sessions(self):
        saved_states = get_all_server_config_key(MUSIC_SAVED_STATE_KEY)
        for guild_id, saved in saved_states.items():
            if not isinstance(saved, dict):
                continue
            if saved.get("version") != MUSIC_SAVED_STATE_VERSION:
                if saved.get("uris"):
                    guild = self.bot.get_guild(guild_id)
                    log("Found a legacy music queue; missing voice channel ID, use /music restore-queue to restore manually.", level=logging.WARNING, module_name="Music", guild=guild)
                continue

            guild = self.bot.get_guild(guild_id)
            if not guild:
                log(f"Could not find the server ({guild_id}) for the saved music state; data was kept.", level=logging.WARNING, module_name="Music")
                continue
            try:
                await self._restore_saved_session(guild, saved)
            except Exception as e:
                log(f"Unexpected error while restoring server music state: {e}", level=logging.ERROR, module_name="Music", guild=guild)

    def _schedule_saved_sessions_restore(self):
        if self._restore_started:
            return
        self._restore_started = True
        self._restore_task = asyncio.create_task(self._restore_saved_sessions())

        def _restore_finished(task: asyncio.Task):
            if self._restore_task is task:
                self._restore_task = None
            if task.cancelled():
                return
            error = task.exception()
            if error:
                log(f"Auto-restore music background task failed: {error}", level=logging.ERROR, module_name="Music")

        self._restore_task.add_done_callback(_restore_finished)

    # ========== 工作階段與權限 ==========

    def _create_session(self, guild, *, owner=None, text_channel=None) -> MusicSession:
        session = ensure_session(guild.id)
        owner_id = getattr(owner, "id", None) if owner is not None else None
        if isinstance(owner_id, int) and not getattr(owner, "bot", False):
            session.owner_id = owner_id
            session.owner_since = time.time()
        if text_channel is not None:
            session.text_channel = text_channel
        return session

    @staticmethod
    def _human_members(channel) -> list:
        return [member for member in (getattr(channel, "members", None) or []) if not getattr(member, "bot", False)]

    def _vote_pool(self, player) -> set[int]:
        """可以投票跳過的人：頻道內沒有拒聽的真人。"""
        return self._listener_ids(getattr(player, "channel", None))

    def _listener_ids(self, channel) -> set[int]:
        """頻道內沒有拒聽的真人（投票跳過與 Rich Presence 共用）。"""
        pool: set[int] = set()
        for member in self._human_members(channel):
            voice = getattr(member, "voice", None)
            if voice is not None and (getattr(voice, "self_deaf", False) or getattr(voice, "deaf", False)):
                continue
            member_id = getattr(member, "id", None)
            if isinstance(member_id, int):
                pool.add(member_id)
        return pool

    @staticmethod
    def _votes_required(listeners: int) -> int:
        return max(1, listeners // 2 + 1)

    @staticmethod
    def _is_admin(member) -> bool:
        permissions = getattr(member, "guild_permissions", None)
        if permissions is None:
            return False
        return bool(
            getattr(permissions, "administrator", False)
            or getattr(permissions, "manage_guild", False)
            or getattr(permissions, "manage_channels", False)
            or getattr(permissions, "move_members", False)
        )

    @staticmethod
    def _member_in_channel(member, player) -> bool:
        channel = getattr(player, "channel", None)
        voice_channel = getattr(getattr(member, "voice", None), "channel", None)
        return bool(channel is not None and voice_channel is not None and voice_channel.id == channel.id)

    def _owner_present(self, session: MusicSession, player) -> bool:
        if session.owner_id is None:
            return False
        return any(getattr(member, "id", None) == session.owner_id for member in self._human_members(getattr(player, "channel", None)))

    def _resolve_actor(self, guild, member, session: Optional[MusicSession], player) -> Actor:
        """判斷操作者身分；沒有擁有者時，頻道裡第一個操作的人會自動成為擁有者。"""
        in_channel = self._member_in_channel(member, player)
        member_id = getattr(member, "id", None)
        humans = self._human_members(getattr(player, "channel", None))
        is_alone = in_channel and len(humans) == 1 and getattr(humans[0], "id", None) == member_id
        if (
            session is not None
            and session.owner_id is None
            and in_channel
            and isinstance(member_id, int)
            and not getattr(member, "bot", False)
        ):
            self._set_owner(guild, session, member, notice="music.notice.owner_claimed_auto")
        return Actor(
            member=member,
            in_channel=in_channel,
            is_owner=session is not None and member_id is not None and session.owner_id == member_id,
            is_admin=self._is_admin(member),
            is_alone=is_alone,
        )

    def _set_owner(self, guild, session: MusicSession, member, *, notice: Optional[str] = None, **params: Any) -> None:
        previous = session.owner_id
        member_id = getattr(member, "id", None) if member is not None else None
        session.owner_id = member_id if isinstance(member_id, int) else None
        session.owner_since = time.time()
        task = session.owner_task
        session.owner_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        if notice:
            if session.owner_id is not None:
                params.setdefault("user", f"<@{session.owner_id}>")
            if previous is not None:
                params.setdefault("previous", f"<@{previous}>")
            session.set_notice(notice, **params)
        self._schedule_panel(guild.id)

    def _pick_successor(self, session: MusicSession, player):
        candidates = [
            member for member in self._human_members(getattr(player, "channel", None))
            if isinstance(getattr(member, "id", None), int) and member.id != session.owner_id
        ]
        if not candidates:
            return None
        requested: dict[int, int] = {}
        tracks = list(session.queue)
        current = getattr(player, "current", None)
        if current is not None:
            tracks.append(current)
        for track in tracks:
            requester_id = _requester_id(track)
            if requester_id is not None:
                requested[requester_id] = requested.get(requester_id, 0) + 1
        ranked = max(enumerate(candidates), key=lambda pair: (requested.get(pair[1].id, 0), -pair[0]))
        return ranked[1]

    def _start_owner_grace(self, guild, session: MusicSession) -> None:
        if session.owner_id is None:
            return
        task = session.owner_task
        if task is not None and not task.done():
            return
        session.owner_task = self._spawn(self._owner_grace_timeout(guild.id, session.owner_id))

    async def _owner_grace_timeout(self, guild_id: int, owner_id: int):
        try:
            await asyncio.sleep(OWNER_GRACE_SECONDS)
        except asyncio.CancelledError:
            return
        session = get_session(guild_id)
        guild = self.bot.get_guild(guild_id)
        if session is None or session.closing or guild is None or session.owner_id != owner_id:
            return
        if session.owner_task is asyncio.current_task():
            session.owner_task = None
        player = guild.voice_client
        if player is None or getattr(player, "channel", None) is None or self._owner_present(session, player):
            return
        successor = self._pick_successor(session, player)
        # 交接結果只顯示在播放面板上，不另外發訊息洗版
        if successor is None:
            self._set_owner(guild, session, None, notice="music.notice.owner_left_none", previous=f"<@{owner_id}>")
        else:
            self._set_owner(guild, session, successor, notice="music.notice.owner_transferred_auto")

    # ========== 自動離開 ==========

    def _start_empty_channel_timer(self, guild: discord.Guild, player: lava_lyra.Player):
        channel = getattr(player, "channel", None)
        if not channel:
            return
        if not self._human_members(channel) and guild.id not in leave_timers:
            leave_timers[guild.id] = asyncio.create_task(self._auto_leave_after_timeout(guild.id, player))

    def _cancel_empty_channel_timer(self, guild_id: int) -> None:
        task = leave_timers.get(guild_id)
        if task is None or task is asyncio.current_task():
            return
        leave_timers.pop(guild_id, None)
        task.cancel()

    async def _auto_leave_after_timeout(self, guild_id: int, player: lava_lyra.Player):
        """語音頻道 5 分鐘沒有真人就離開。"""
        try:
            await asyncio.sleep(EMPTY_CHANNEL_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            return
        # 先把自己從登記表移除，後續清理就不會取消到正在執行的自己
        if leave_timers.get(guild_id) is asyncio.current_task():
            leave_timers.pop(guild_id, None)
        channel = getattr(player, "channel", None)
        if channel is None or self._human_members(channel):
            return
        guild = self.bot.get_guild(guild_id) or getattr(player, "guild", None)
        if guild is None:
            return
        try:
            async with i18n.guild_scope(guild_id):
                async with self._lock_for(guild_id):
                    if guild.voice_client is player and not self._human_members(player.channel):
                        await self._disconnect(guild, reason="empty")
        except Exception as e:
            log(f"Auto-leave failed: {e}", level=logging.ERROR, module_name="Music", guild=guild)

    def _enter_idle(self, guild, session: MusicSession) -> None:
        """隊列播完（或播放中斷）後等待新歌曲，逾時才離開。"""
        session.skip_votes.clear()
        task = session.idle_task
        if task is None or task.done():
            session.idle_deadline = time.time() + IDLE_TIMEOUT_SECONDS
            session.idle_task = self._spawn(self._idle_timeout(guild.id))
        self._schedule_panel(guild.id, repost=session.halted)
        # 隊列播完或連續失敗（_halt）：清除聽眾的活動狀態
        self._presence_sync(guild.id)

    @staticmethod
    def _leave_idle(session: MusicSession) -> None:
        task = session.idle_task
        session.idle_task = None
        session.idle_deadline = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def _idle_timeout(self, guild_id: int):
        try:
            await asyncio.sleep(IDLE_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            return
        session = get_session(guild_id)
        guild = self.bot.get_guild(guild_id)
        if session is None or session.closing or guild is None:
            return
        if session.idle_task is not asyncio.current_task():
            return
        player = guild.voice_client
        if session.radio_station or (player is not None and getattr(player, "current", None) is not None):
            return
        try:
            async with i18n.guild_scope(guild_id):
                async with self._lock_for(guild_id):
                    if (self._current_playback(guild, player, session)
                            and session.idle_task is asyncio.current_task()
                            and not session.radio_station and getattr(player, "current", None) is None):
                        session.idle_task = None
                        await self._disconnect(guild, reason="idle")
        except Exception as e:
            log(f"Idle leave failed: {e}", level=logging.ERROR, module_name="Music", guild=guild)

    # ========== 斷線與清理 ==========

    async def _disconnect(self, guild, *, reason: Optional[str], actor_id: Optional[int] = None, announce: bool = True):
        session = get_session(guild.id)
        if session is not None:
            if session.closing:
                return
            session.closing = True
        player = guild.voice_client
        if player is not None:
            try:
                await player.stop()
            except Exception:
                pass
            try:
                await player.destroy()
            except Exception:
                pass
        await self._teardown(guild.id, reason=reason, actor_id=actor_id, announce=announce, session=session)

    async def _teardown(
        self,
        guild_id: int,
        *,
        reason: Optional[str] = None,
        actor_id: Optional[int] = None,
        announce: bool = True,
        session: Optional[MusicSession] = None,
        restore_hint: bool = False,
    ):
        """統一的清理方法：取消計時器、收掉面板、移除工作階段。"""
        registered = sessions.get(guild_id)
        if session is None:
            session = registered
        if registered is session and self._cancel_pending_restore(guild_id) is not None:
            # 還原的工作階段在穩定確認前就結束了（例如有人按停止）：保存的狀態已經用掉，
            # 不清掉的話下次啟動又會自動還原一次。還原失敗與關機都會先取消待確認的還原，不會走到這裡。
            if not set_server_config(guild_id, MUSIC_SAVED_STATE_KEY, None):
                log("Failed to clear the consumed music saved state", level=logging.WARNING, module_name="Music")
        if registered is session:
            self._cancel_empty_channel_timer(guild_id)
            self._radio_last_announced.pop(guild_id, None)
        if registered is session and session is not None:
            sessions.pop(guild_id, None)
            self._presence_anchors.pop(guild_id, None)
        # 以目前登記的工作階段重新同步：被拆掉的就清除；已經有新的工作階段接手則不會誤刪它的狀態
        self._presence_sync(guild_id)
        radio_station = session.radio_station if session else None
        if session is not None:
            session.closing = True
            current = asyncio.current_task()
            for task in (session.panel_task, session.idle_task, session.owner_task):
                if task is not None and not task.done() and task is not current:
                    task.cancel()
            try:
                await self._finalize_panel(
                    guild_id,
                    session,
                    reason if announce else None,
                    actor_id=actor_id,
                    restore_hint=restore_hint,
                )
            except Exception as e:
                log(f"Failed to finalize the music panel: {e}", level=logging.WARNING, module_name="Music")
            view = session.panel_view
            session.panel_view = None
            if view is not None:
                view.stop()
        if radio_station:
            try:
                await self._stop_radio_listener_if_unused(radio_station)
            except Exception as e:
                log(f"Failed to stop the radio listener: {e}", level=logging.WARNING, module_name="Music")
        self._emit_explore_update(guild_id)

    async def _cleanup_player(self, guild_id: int, send_message: bool = False, message: Optional[str] = None):
        """相容舊介面：清除工作階段，不另外公告。"""
        await self._teardown(guild_id, announce=False)

    # ========== 播放面板 ==========

    def _schedule_panel(self, guild_id: int, *, repost: bool = False, delay: float = PANEL_UPDATE_DELAY) -> None:
        session = get_session(guild_id)
        if session is None or session.closing:
            return
        session.panel_dirty = True
        if repost:
            session.panel_repost = True
        task = session.panel_task
        if task is not None and not task.done():
            return
        try:
            session.panel_task = self._spawn(self._panel_worker(guild_id, delay))
        except RuntimeError:
            session.panel_task = None

    async def _panel_worker(self, guild_id: int, delay: float):
        try:
            while True:
                await asyncio.sleep(delay)
                session = get_session(guild_id)
                if session is None or session.closing or not session.panel_dirty:
                    return
                # 取消（立即刷新、結束工作階段）只能打斷上面的等待；已經開始的發送要跑完，
                # 否則訊息送出去了卻沒記下 ID，就會在頻道留下一個沒人管的舊面板。
                # 之後拿 panel_lock 的人會等這次發送結束再接手。
                await asyncio.shield(self._flush_panel(guild_id))
        except asyncio.CancelledError:
            return
        except Exception as e:
            log(f"Music panel update failed: {e}", level=logging.WARNING, module_name="Music")

    async def _flush_panel(self, guild_id: int) -> None:
        session = get_session(guild_id)
        guild = self.bot.get_guild(guild_id)
        if session is None or session.closing or guild is None:
            return
        session.panel_dirty = False
        self._emit_explore_update(guild_id)
        channel = session.text_channel
        player = guild.voice_client
        if channel is None or player is None or getattr(player, "channel", None) is None:
            return
        async with session.panel_lock:
            if session.closing:
                return
            repost = session.panel_repost
            session.panel_repost = False
            for allow_media in (True, False):
                with self._guild_locale(guild_id):
                    view = self._build_panel_view(guild, session, player, allow_media=allow_media)
                try:
                    await self._place_panel(session, channel, view, repost=repost)
                    return
                except discord.HTTPException as e:
                    # 封面網址被 Discord 拒絕時（400），改用沒有縮圖的版本重送
                    if getattr(e, "status", None) == 400 and allow_media:
                        continue
                    log(f"Failed to update the music panel: {e}", level=logging.WARNING, module_name="Music", guild=guild)
                    return
                except Exception as e:
                    log(f"Failed to update the music panel: {e}", level=logging.WARNING, module_name="Music", guild=guild)
                    return

    async def _place_panel(self, session: MusicSession, channel, view: MusicPanelView, *, repost: bool) -> None:
        """編輯現有面板；換歌時若面板已不在最下方就重新發送（像置底訊息）。"""
        message_id = session.panel_message_id
        if message_id is not None and repost and getattr(channel, "last_message_id", None) == message_id:
            repost = False
        old_view = session.panel_view
        if message_id is not None and not repost:
            try:
                await channel.get_partial_message(message_id).edit(view=view, allowed_mentions=NO_PINGS)
                session.panel_view = view
                self._retire_view(old_view, view)
                return
            except discord.NotFound:
                session.panel_message_id = message_id = None
        message = await channel.send(view=view, allowed_mentions=NO_PINGS)
        session.panel_message_id = message.id
        session.panel_view = view
        self._retire_view(old_view, view)
        if message_id is not None:
            self._spawn(self._delete_message_by_id(channel, message_id))

    @staticmethod
    def _retire_view(old_view, new_view) -> None:
        if old_view is not None and old_view is not new_view:
            old_view.stop()

    async def _refresh_panel_now(self, guild_id: int) -> None:
        session = get_session(guild_id)
        if session is None or session.closing:
            return
        task = session.panel_task
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        session.panel_task = None
        await self._flush_panel(guild_id)

    @staticmethod
    async def _delete_message_by_id(channel, message_id: int) -> None:
        try:
            await channel.get_partial_message(message_id).delete()
        except Exception:
            pass

    @staticmethod
    async def _strip_message_controls(message) -> None:
        """刪除失效的舊播放面板（機器人自己的訊息）。"""
        if message is None:
            return
        try:
            await message.delete()
        except Exception:
            pass

    async def _finalize_panel(
        self,
        guild_id: int,
        session: MusicSession,
        reason: Optional[str],
        *,
        actor_id: Optional[int] = None,
        restore_hint: bool = False,
    ) -> None:
        """工作階段結束時把面板換成摘要卡片（不含控制項）。"""
        channel = session.text_channel
        if channel is None:
            return
        with self._guild_locale(guild_id):
            view = self._build_final_view(session, reason, actor_id=actor_id, restore_hint=restore_hint)
        async with session.panel_lock:
            message_id = session.panel_message_id
            session.panel_message_id = None
            if message_id is not None:
                in_place = reason in (None, "stopped") or getattr(channel, "last_message_id", None) == message_id
                if in_place:
                    try:
                        await channel.get_partial_message(message_id).edit(view=view, allowed_mentions=NO_PINGS)
                        return
                    except Exception:
                        pass
                await self._delete_message_by_id(channel, message_id)
            if reason is None or (reason == "stopped" and message_id is None):
                return
            try:
                await channel.send(view=view, allowed_mentions=NO_PINGS)
            except Exception as e:
                log(f"Failed to send the music session summary: {e}", level=logging.WARNING, module_name="Music")

    # ========== 播放流程 ==========

    @staticmethod
    def _push_history(session: MusicSession, track) -> None:
        if track is None:
            return
        if session.history and session.history[-1] is track:
            return
        session.history.append(track)

    @staticmethod
    async def _start_playback(player, track, *, start: int = 0) -> None:
        """送出播放請求；失敗時還原 player.current，免得面板和閒置判斷以為還在播。"""
        node = getattr(player, "node", None)
        if node is not None and (not getattr(node, "_available", True) or not getattr(node, "_session_id", True)):
            # 節點斷線時 lava_lyra 的 play() 會直接 return，既不播放也不報錯
            raise RuntimeError(t("music.value.node_unavailable"))
        previous = getattr(player, "current", None)
        try:
            if start > 0:
                await player.play(track, start=start)
            else:
                await player.play(track)
        except BaseException:
            # lava_lyra 在送出請求前就把 current 設成新歌；請求失敗時 Lavalink 仍維持原本的狀態
            if getattr(player, "current", None) is track and hasattr(player, "_current"):
                player._current = previous
            raise

    async def _play_track(self, guild, player, session: MusicSession, track, *, start: int = 0) -> bool:
        try:
            await self._start_playback(player, track, start=start)
        except Exception as e:
            session.consecutive_failures += 1
            session.set_notice(
                "music.notice.track_failed",
                title=_track_title(track, 60),
                error=_escape(_truncate(str(e), 150)),
            )
            log(f"Failed to start a track: {e}", level=logging.ERROR, module_name="Music", guild=guild)
            return False
        session.halted = False
        session.skip_votes.clear()
        session.track_started_at = time.time()
        self._presence_anchor(guild.id, track, start)
        self._leave_idle(session)
        return True

    def _halt(self, guild, session: MusicSession) -> None:
        session.halted = True
        session.set_notice("music.notice.halted", count=session.consecutive_failures)
        self._enter_idle(guild, session)

    async def _play_next(self, guild, player, session: MusicSession) -> bool:
        """播放隊列下一首（隊列空了就自動播放或進入閒置）。呼叫者需持有伺服器鎖。"""
        attempts = 0
        while not session.closing:
            track = session.queue.get()
            if track is None and session.autoplay:
                track = await self._autoplay_pick(guild, player, session)
            if track is None:
                self._enter_idle(guild, session)
                return False
            if await self._play_track(guild, player, session, track):
                return True
            attempts += 1
            if attempts >= MAX_CONSECUTIVE_FAILURES or session.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                self._halt(guild, session)
                return False
        return False

    async def _advance(self, guild, player, session: MusicSession, *, finished=None) -> bool:
        """一首歌自然播完後依循環模式決定下一首。呼叫者需持有伺服器鎖。"""
        if finished is not None:
            if session.loop_mode == LoopMode.TRACK:
                if await self._play_track(guild, player, session, finished):
                    return True
            else:
                self._push_history(session, finished)
                if session.loop_mode == LoopMode.QUEUE:
                    session.queue.add(finished)
        return await self._play_next(guild, player, session)

    async def _skip_current(self, guild, player, session: MusicSession):
        """跳過目前的歌曲。呼叫者需持有伺服器鎖。"""
        current = getattr(player, "current", None)
        session.consecutive_failures = 0
        session.halted = False
        if current is not None:
            self._push_history(session, current)
            if session.loop_mode == LoopMode.QUEUE:
                session.queue.add(current)
        started = await self._play_next(guild, player, session)
        if not started and getattr(player, "current", None) is not None:
            try:
                await player.stop()
            except Exception as e:
                log(f"Failed to stop after skip: {e}", level=logging.WARNING, module_name="Music", guild=guild)
        self._schedule_panel(guild.id)
        return current

    async def _handle_track_failure(self, guild, player, session: MusicSession, track) -> None:
        started_at = session.track_started_at
        if started_at and time.time() - started_at > 15:
            session.consecutive_failures = 0
        session.consecutive_failures += 1
        error = session.last_error or t("music.value.unknown_error")
        session.last_error = None
        session.set_notice(
            "music.notice.track_failed",
            title=_track_title(track, 60) if track is not None else "?",
            error=_escape(_truncate(error, 150)),
        )
        if session.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            self._halt(guild, session)
            return
        await self._play_next(guild, player, session)

    def _fresh_recommendations(self, session: MusicSession, player, results, *, seed=None, limit: int) -> list:
        tracks = results.tracks if isinstance(results, lava_lyra.Playlist) else list(results or [])
        seen = {_track_key(track) for track in session.history}
        seen.update(_track_key(track) for track in session.queue)
        current = getattr(player, "current", None)
        if current is not None:
            seen.add(_track_key(current))
        if seed is not None:
            seen.add(_track_key(seed))
        picks = []
        for track in tracks:
            key = _track_key(track)
            if key in seen:
                continue
            seen.add(key)
            picks.append(track)
            if len(picks) >= limit:
                break
        return picks

    async def _autoplay_pick(self, guild, player, session: MusicSession):
        seed = session.history[-1] if session.history else None
        if seed is None:
            return None
        try:
            results = await asyncio.wait_for(player.get_recommendations(track=seed), timeout=RECOMMEND_TIMEOUT_SECONDS)
        except Exception as e:
            log(f"Autoplay recommendation failed: {e}", level=logging.WARNING, module_name="Music", guild=guild)
            return None
        picks = self._fresh_recommendations(session, player, results, seed=seed, limit=AUTOPLAY_BATCH)
        if not picks:
            return None
        bot_member = getattr(guild, "me", None)
        for track in picks:
            _set_requester(track, bot_member)
        for track in picks[1:]:
            session.queue.add(track)
        session.set_notice("music.notice.autoplay_added", count=len(picks))
        return picks[0]

    @staticmethod
    def _build_filter(preset: str):
        if preset == "bassboost":
            return lava_lyra.Equalizer(tag=FILTER_TAG, levels=[(0, 0.2), (1, 0.18), (2, 0.12), (3, 0.06), (4, 0.02)])
        if preset == "nightcore":
            return lava_lyra.Timescale(tag=FILTER_TAG, speed=1.2, pitch=1.2, rate=1.0)
        if preset == "vaporwave":
            return lava_lyra.Timescale(tag=FILTER_TAG, speed=0.85, pitch=0.85, rate=1.0)
        if preset == "8d":
            return lava_lyra.Rotation(tag=FILTER_TAG, rotation_hertz=0.2)
        if preset == "karaoke":
            return lava_lyra.Karaoke(tag=FILTER_TAG, level=1.0, mono_level=1.0, filter_band=220.0, filter_width=100.0)
        if preset == "soft":
            return lava_lyra.LowPass(tag=FILTER_TAG, smoothing=20.0)
        return None

    @staticmethod
    def _can_fast_apply(player) -> bool:
        track = getattr(player, "current", None)
        return bool(track is not None and getattr(track, "is_seekable", False) and not _is_stream(track))

    async def _apply_filter_preset(self, player, preset: str) -> None:
        """套用音效預設；"off" 會清掉所有濾鏡。"""
        filters = getattr(player, "filters", None)
        has_filters = filters is not None and not getattr(filters, "empty", True)
        if preset not in FILTER_PRESETS or preset == "off":
            if has_filters:
                await player.reset_filters(fast_apply=self._can_fast_apply(player))
            return
        new_filter = self._build_filter(preset)
        if new_filter is None:
            return
        if has_filters:
            await player.reset_filters()
        await player.add_filter(new_filter, fast_apply=self._can_fast_apply(player))

    # ========== 節點與搜尋 ==========

    @staticmethod
    def _available_nodes(preferred=None) -> list:
        nodes = [node for node in lava_lyra.NodePool._nodes.values() if getattr(node, "_available", False)]
        random.shuffle(nodes)
        if preferred is not None and preferred in nodes:
            nodes.remove(preferred)
            nodes.insert(0, preferred)
        return nodes

    async def _load_tracks(self, query: str, *, preferred=None):
        """依序在可用節點上搜尋，節點出錯時換下一個（最多 3 個）。"""
        nodes = self._available_nodes(preferred)
        if not nodes:
            raise LookupError("no_node")
        last_error: Optional[Exception] = None
        for node in nodes[:3]:
            try:
                results = await asyncio.wait_for(node.get_tracks(query), timeout=LOAD_TIMEOUT_SECONDS)
                return results, node
            except Exception as e:
                last_error = e
                log(
                    f"Track lookup failed on node {getattr(node, '_identifier', '?')}: {type(e).__name__}: {e}",
                    level=logging.WARNING,
                    module_name="Music",
                )
        raise last_error or LookupError("no_node")

    @staticmethod
    def _unpack_results(results, *, all_results: bool = False) -> tuple[list, Any]:
        if not results:
            return [], None
        if isinstance(results, lava_lyra.Playlist):
            return list(results.tracks), results
        tracks = list(results)
        return (tracks if all_results else tracks[:1]), None

    def _check_valid_query(self, query: str) -> bool:
        if not query:
            return False

        # 檢查是否 http(s) 開頭
        if not (query.startswith("http://") or query.startswith("https://")):
            return True  # 非 URL 類型的查詢，直接當作搜尋詞使用

        try:
            parsed = urlparse(query)
            if parsed.username is not None or parsed.password is not None or "\\" in parsed.netloc:
                return False
            domain = (parsed.hostname or "").lower()

            # 檢查是否在允許清單內（包含子網域）
            return any(
                domain == d or domain.endswith("." + d)
                for d in ALLOWED_DOMAINS
            )

        except Exception:
            return False

    @commands.Cog.listener()
    async def on_ready(self):
        """初始化 Lavalink / NodeLink 節點（Lyra 自動辨識後端）。"""
        # Rich Presence 獨立於節點：功能關閉或設定不完整時 start() 什麼也不做
        try:
            self._presence.start()
        except Exception as e:
            log(f"Rich Presence failed to start: {type(e).__name__}: {e}", level=logging.WARNING, module_name="Music")
        on_close_tasks.add(self._presence_shutdown)
        if self._nodes_initialized:
            return
        self._nodes_initialized = True

        configured_nodes = [
            (node_type, node_config, f"{prefix}_{i}")
            for node_type, config_key, prefix in (
                ("Lavalink", "lavalink_nodes", "NODE"),
                ("NodeLink", "nodelink_nodes", "NODELINK"),
            )
            for i, node_config in enumerate(config(config_key, []))
        ]
        if not configured_nodes:
            log("No music nodes configured; set lavalink_nodes or nodelink_nodes in config.json", level=logging.ERROR, module_name="Music")
            return

        connected = 0
        for node_type, node_config, default_identifier in configured_nodes:
            identifier = node_config.get("id", default_identifier)
            display_name = node_config.get("name", identifier)
            try:
                await lava_lyra.NodePool.create_node(
                    bot=self.bot,
                    host=node_config.get("host", "localhost"),
                    port=node_config.get("port", 2333),
                    password=node_config.get("password", "youshallnotpass"),
                    identifier=identifier,
                    lyrics=node_config.get("lyrics", False),
                    search=node_config.get("search", True),
                    fallback=node_config.get("fallback", True),
                    secure=node_config.get("secure", False),
                )
                self.node_names[identifier] = display_name
                connected += 1
                log(f"Created {node_type} node: {display_name} ({node_config.get('host')}:{node_config.get('port')})", module_name="Music")
            except Exception as e:
                log(f"Failed to connect to {node_type} node {display_name}: {e}", level=logging.ERROR, module_name="Music")

        if connected == 0:
            log("All music nodes failed to connect", level=logging.ERROR, module_name="Music")
        else:
            log(f"Successfully connected {connected}/{len(configured_nodes)} music nodes", module_name="Music")
            self._schedule_saved_sessions_restore()
        on_close_tasks.add(self.music_quit_task)
        on_close_tasks.add(self._shutdown_radio_tasks)

    # ========== 電台 ==========

    async def _get_http_session(self) -> aiohttp.ClientSession:
        if self._http_session is None or self._http_session.closed:
            timeout = aiohttp.ClientTimeout(
                total=None,
                connect=15,
                sock_connect=15,
                sock_read=None,
            )
            self._http_session = aiohttp.ClientSession(
                timeout=timeout,
                headers={"User-Agent": "Mozilla/5.0"},
            )
        return self._http_session

    def _start_background_task(self, station_key: str, coro):
        task = asyncio.create_task(coro)
        self._radio_tasks[station_key] = task

        def _cleanup(done_task: asyncio.Task):
            if self._radio_tasks.get(station_key) is done_task:
                self._radio_tasks.pop(station_key, None)

        task.add_done_callback(_cleanup)
        return task

    def _get_station(self, station_key: Optional[str]) -> Optional[RadioStation]:
        return RADIO_STATIONS.get(station_key) if station_key else None

    def _guild_has_active_radio_station(self, guild: discord.Guild, station_key: str) -> bool:
        session = get_session(guild.id)
        if session is None or session.closing or session.radio_station != station_key:
            return False

        player: lava_lyra.Player = guild.voice_client
        if not player or not player.channel:
            return False

        return bool(player.is_playing)

    def _has_active_radio_station(self, station_key: str) -> bool:
        for guild_id, session in list(sessions.items()):
            if session.radio_station != station_key or session.closing:
                continue
            guild = self.bot.get_guild(guild_id)
            if guild is not None and self._guild_has_active_radio_station(guild, station_key):
                return True
        return False

    def _ensure_radio_listener(self, station_key: str):
        if not self._has_active_radio_station(station_key):
            return

        task = self._radio_tasks.get(station_key)
        if task and not task.done():
            return

        loop_factory = self._radio_loop_factory(station_key)
        if loop_factory:
            self._start_background_task(station_key, loop_factory())

    def _radio_loop_factory(self, station_key: str) -> Optional[Callable[[], Awaitable[None]]]:
        if station_key in LISTEN_MOE_GATEWAYS:
            return partial(self._listen_moe_loop, station_key)
        if station_key == "r-a-dio":
            return self._r_a_dio_loop
        if station_key in RADIO_POLLERS:
            return partial(self._poll_radio_loop, station_key)
        return None

    async def _stop_radio_listener_if_unused(self, station_key: str):
        if self._has_active_radio_station(station_key):
            return

        task = self._radio_tasks.pop(station_key, None)
        if not task:
            return

        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _refresh_radio_listeners(self):
        for station_key in RADIO_STATIONS:
            if self._has_active_radio_station(station_key):
                self._ensure_radio_listener(station_key)
            else:
                await self._stop_radio_listener_if_unused(station_key)

    def _get_guild_radio_station(self, guild_id: int) -> Optional[RadioStation]:
        session = get_session(guild_id)
        if session is None or not session.radio_station:
            return None
        return self._get_station(session.radio_station)

    def _is_radio_mode(self, guild_id: int) -> bool:
        session = get_session(guild_id)
        return bool(session and session.radio_station)

    async def _ensure_not_radio_mode(self, target, guild_id: int) -> bool:
        station = self._get_guild_radio_station(guild_id)
        if not station:
            return True

        message = t("music.err.radio_mode_active", station=station.display_name)
        if isinstance(target, discord.Interaction):
            await target.followup.send(message, ephemeral=True)
        else:
            await target.send(message)
        return False

    def _set_radio_info(self, station_key: str, info: dict[str, Any]):
        if not info:
            return

        previous_signature = self._get_radio_signature(self._latest_radio_info.get(station_key, {}))
        self._latest_radio_info[station_key] = info

        if not self._is_valid_radio_info(info):
            return

        self._radio_info_events[station_key].set()
        signature = self._get_radio_signature(info)
        if signature and signature != previous_signature:
            self._spawn(self._broadcast_radio_update(station_key, signature))

    def _get_radio_info(self, station_key: str) -> dict[str, Any]:
        return self._latest_radio_info.get(station_key, {})

    def _is_valid_radio_info(self, info: dict[str, Any]) -> bool:
        return bool(info.get("title") or info.get("display"))

    def _get_radio_signature(self, info: dict[str, Any]) -> Optional[str]:
        if not self._is_valid_radio_info(info):
            return None
        return f"{info.get('artist', '')}|{info.get('title', '')}|{info.get('display', '')}"

    async def _wait_for_valid_radio_info(self, station_key: str, timeout: float = 10.0) -> Optional[dict[str, Any]]:
        current = self._get_radio_info(station_key)
        if self._is_valid_radio_info(current):
            return current

        event = self._radio_info_events[station_key]
        event.clear()
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

        updated = self._get_radio_info(station_key)
        if self._is_valid_radio_info(updated):
            return updated
        return None

    async def _broadcast_radio_update(self, station_key: str, signature: str):
        """電台換曲：更新收聽中伺服器的播放面板（並移到最下方）。"""
        for guild_id, session in list(sessions.items()):
            if session.radio_station != station_key or session.closing:
                continue
            guild = self.bot.get_guild(guild_id)
            if guild is None or not self._guild_has_active_radio_station(guild, station_key):
                continue
            if self._radio_last_announced.get(guild_id) == signature:
                continue
            self._radio_last_announced[guild_id] = signature
            self._schedule_panel(guild_id, repost=True)
            self._presence_sync(guild_id)

    def _parse_listen_moe_payload(self, payload: dict[str, Any]) -> Optional[dict[str, Any]]:
        song = payload.get("song") or {}
        if not song:
            return None

        title = song.get("title") or "Unknown Title"
        artists = [artist for artist in (song.get("artists") or []) if isinstance(artist, dict)]
        artist_names = [artist.get("nameRomaji") or artist.get("name") for artist in artists if artist.get("nameRomaji") or artist.get("name")]
        artist_text = ", ".join(artist_names) if artist_names else "Unknown Artist"
        primary_artist = artists[0] if artists else None
        artist_image = primary_artist.get("image") if primary_artist else None
        artist_id = primary_artist.get("id") if primary_artist else None
        artist_url = f"https://listen.moe/artists/{artist_id}" if artist_id else None
        if artist_image:
            artist_image = f"https://cdn.listen.moe/artists/{quote(artist_image)}"

        sources = [source for source in (song.get("sources") or []) if isinstance(source, dict)]
        source = sources[0] if sources else {}
        source_name = source.get("nameRomaji") or source.get("name")

        album_image = None
        albums = [album for album in (song.get("albums") or []) if isinstance(album, dict)]
        album = albums[0] if albums else None
        album_name = (album.get("nameRomaji") or album.get("name")) if album else None
        if album and album.get("image"):
            album_image = f"https://cdn.listen.moe/covers/{quote(album.get('image'))}"

        duration = song.get("duration") or 0

        return {
            "title": title,
            "artist": artist_text,
            "artist_image": artist_image,
            "artist_url": artist_url,
            "display": f"{artist_text} - {title}",
            "album": album_name,
            "source_name": source_name,
            "thumbnail": album_image,
            "duration": duration * 1000 if duration else 0,
            "start_time": payload.get("startTime"),
            "url": "https://listen.moe/",
            "station": "LISTEN.moe",
        }

    def _parse_r_a_dio_metadata_html(self, raw_html: str) -> dict[str, Any]:
        info: dict[str, Any] = {
            "station": "r-a-d.io",
            "url": "https://r-a-d.io/",
        }

        title_match = re.search(r'<div id="metadata"[^>]*>(.*?)</div>', raw_html, re.S)
        if title_match:
            display = html.unescape(re.sub(r"<[^>]+>", "", title_match.group(1))).strip()
            if display:
                info["display"] = display
                if " - " in display:
                    artist, title = display.split(" - ", 1)
                    info["artist"] = artist.strip()
                    info["title"] = title.strip()
                else:
                    info["title"] = display

        tags_match = re.search(r'<div id="now-playing-tags"[^>]*>(.*?)</div>', raw_html, re.S)
        if tags_match:
            # as album
            album = html.unescape(re.sub(r"<[^>]+>", "", tags_match.group(1))).strip()
            info["album"] = album

        listeners_match = re.search(r'listener-count">(\d+)</span>', raw_html)
        if listeners_match:
            info["listeners"] = int(listeners_match.group(1))

        progress_match = re.search(r'<span id="progress-current"[^>]*>(.*?)</span>\s*/\s*<span id="progress-max">(.*?)</span>', raw_html, re.S)
        if progress_match:
            info["progress_text"] = f"{html.unescape(progress_match.group(1)).strip()} / {html.unescape(progress_match.group(2)).strip()}"

        return info

    async def _play_radio_stream(self, player: lava_lyra.Player, station: RadioStation):
        results = await player.get_tracks(station.stream_url)
        if not results:
            raise RuntimeError(t("music.err.radio_stream_load_failed", station=station.display_name))

        track = results.tracks[0] if isinstance(results, lava_lyra.Playlist) else results[0]
        await self._start_playback(player, track)

    async def _activate_radio_mode(self, guild: discord.Guild, channel: discord.abc.Messageable, player: lava_lyra.Player, station: RadioStation):
        session = ensure_session(guild.id)
        previous_station = session.radio_station
        previous_queue = list(session.queue)
        previous_loop = session.loop_mode
        session.queue.clear()
        session.loop_mode = LoopMode.OFF
        session.radio_station = station.key
        session.skip_votes.clear()
        session.consecutive_failures = 0
        session.halted = False
        self._leave_idle(session)
        self._radio_last_announced.pop(guild.id, None)
        if channel is not None:
            session.text_channel = channel
        try:
            await self._play_radio_stream(player, station)
        except BaseException:
            # 串流載入失敗：換台沒有發生，把隊列和循環模式還給使用者
            session.radio_station = previous_station
            session.loop_mode = previous_loop
            session.queue.clear()
            session.queue.extend(previous_queue)
            raise
        self._ensure_radio_listener(station.key)
        if previous_station and previous_station != station.key:
            await self._stop_radio_listener_if_unused(previous_station)
        self._schedule_panel(guild.id, repost=True)
        self._presence_sync(guild.id)

    async def _recover_radio_stream(self, guild, player, session: MusicSession, station: RadioStation) -> None:
        def still_interrupted():
            return (self._current_playback(guild, player, session)
                    and session.radio_station == station.key and getattr(player, "current", None) is None)

        if session.radio_recovering or not still_interrupted():
            return
        session.radio_recovering = True
        try:
            if session.track_started_at and time.time() - session.track_started_at > 30:
                session.consecutive_failures = 0
            self._presence_sync(guild.id)
            for delay in RADIO_RETRY_DELAYS:
                # Leave the lock free while backing off: a stop or station switch wins.
                await asyncio.sleep(delay)
                async with self._lock_for(guild.id):
                    if not still_interrupted():
                        return
                    if session.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                        break
                    session.consecutive_failures += 1
                    try:
                        await asyncio.wait_for(self._play_radio_stream(player, station), timeout=LOAD_TIMEOUT_SECONDS)
                    except Exception as error:
                        log(f"Radio reconnect failed ({type(error).__name__})", level=logging.WARNING,
                            module_name="Music", guild=guild)
                        continue
                    if not self._current_playback(guild, player, session) or session.radio_station != station.key:
                        return
                    if getattr(player, "current", None) is not None:
                        session.track_started_at = time.time()
                        self._ensure_radio_listener(station.key)
                        self._schedule_panel(guild.id)
                        return
            async with self._lock_for(guild.id):
                if not still_interrupted():
                    return
                session.radio_station = None
                session.consecutive_failures = 0
                session.track_started_at = None
                session.set_notice("music.notice.radio_interrupted", station=station.display_name)
                self._radio_last_announced.pop(guild.id, None)
                self._presence_anchor(guild.id, None)
                self._enter_idle(guild, session)
                await self._stop_radio_listener_if_unused(station.key)
        finally:
            session.radio_recovering = False

    async def _listen_moe_loop(self, station_key: str = "listenmoe"):
        gateway = LISTEN_MOE_GATEWAYS[station_key]
        while self._has_active_radio_station(station_key):
            try:
                session = await self._get_http_session()
                async with session.ws_connect(gateway) as ws:
                    heartbeat_task: Optional[asyncio.Task] = None
                    try:
                        async for msg in ws:
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                continue

                            data = msg.json()
                            op = data.get("op")
                            if op == 0:
                                if heartbeat_task:
                                    heartbeat_task.cancel()
                                interval = max((data.get("d", {}).get("heartbeat") or 35000) / 1000, 5)

                                async def _heartbeat():
                                    while True:
                                        await asyncio.sleep(interval)
                                        await ws.send_json({"op": 9})

                                heartbeat_task = asyncio.create_task(_heartbeat())
                                await ws.send_json({"op": 9})
                                continue

                            if op != 1:
                                continue

                            payload = data.get("d", {})
                            parsed = self._parse_listen_moe_payload(payload)
                            if parsed:
                                self._set_radio_info(station_key, parsed)
                    finally:
                        if heartbeat_task:
                            heartbeat_task.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log(
                    f"{RADIO_STATIONS[station_key].display_name} websocket disconnected: {type(e).__name__}: {e!r}",
                    level=logging.WARNING,
                    module_name="Music",
                )
                if not self._has_active_radio_station(station_key):
                    break
                await asyncio.sleep(5)

    async def _poll_radio_loop(self, station_key: str):
        """沒有推送通道的電台：查詢正在播放的 API，換曲時間已知時等到換曲後再查。"""
        url, parser = RADIO_POLLERS[station_key]
        failures = 0
        while self._has_active_radio_station(station_key):
            try:
                session = await self._get_http_session()
                async with session.get(
                    url,
                    headers={"Accept": "application/json"},
                    timeout=aiohttp.ClientTimeout(total=RADIO_POLL_TIMEOUT_SECONDS),
                ) as response:
                    response.raise_for_status()
                    payload = await response.json(content_type=None)
                info = parser(payload)
                if info:
                    self._set_radio_info(station_key, info)
                failures = 0
                delay = _radio_poll_delay(info)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                failures += 1
                if failures == 1 or failures % 10 == 0:
                    log(
                        f"{RADIO_STATIONS[station_key].display_name} now-playing lookup failed ({failures}x): {type(e).__name__}: {e!r}",
                        level=logging.WARNING,
                        module_name="Music",
                    )
                delay = min(5 * failures, RADIO_POLL_MAX_SECONDS * 2)
            await asyncio.sleep(delay)

    async def _r_a_dio_loop(self):
        while self._has_active_radio_station("r-a-dio"):
            try:
                session = await self._get_http_session()
                async with session.get(
                    "https://r-a-d.io/v1/sse?theme=default-dark",
                    headers={"Accept": "text/event-stream"},
                ) as response:
                    event_name = None
                    data_lines: list[str] = []
                    async for raw_line in response.content:
                        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                        if line.startswith("event:"):
                            event_name = line.split(":", 1)[1].strip()
                            continue
                        if line.startswith("data:"):
                            data_lines.append(line.split(":", 1)[1].lstrip())
                            continue
                        if line != "":
                            continue

                        if event_name == "metadata":
                            parsed = self._parse_r_a_dio_metadata_html("\n".join(data_lines))
                            self._set_radio_info("r-a-dio", parsed)
                        elif event_name == "listeners":
                            match = re.search(r"(\d+)", "\n".join(data_lines))
                            if match:
                                current = self._get_radio_info("r-a-dio").copy()
                                current["listeners"] = int(match.group(1))
                                self._set_radio_info("r-a-dio", current)

                        event_name = None
                        data_lines = []
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log(
                    f"r-a-d.io eventstream disconnected: {type(e).__name__}: {e!r}",
                    level=logging.WARNING,
                    module_name="Music",
                )
                if not self._has_active_radio_station("r-a-dio"):
                    break
                await asyncio.sleep(5)

    async def _shutdown_radio_tasks(self):
        for task in list(self._radio_tasks.values()):
            task.cancel()
        if self._radio_tasks:
            await asyncio.gather(*self._radio_tasks.values(), return_exceptions=True)
        self._radio_tasks.clear()

        for task in list(self._notification_tasks):
            task.cancel()
        if self._notification_tasks:
            await asyncio.gather(*self._notification_tasks, return_exceptions=True)
        self._notification_tasks.clear()

        if self._http_session and not self._http_session.closed:
            await self._http_session.close()
        self._http_session = None

    async def music_quit_task(self):
        """機器人關閉時，先保存所有播放工作階段再清理播放器。"""
        if self._shutdown_started:
            return
        self._shutdown_started = True

        restore_task = self._restore_task
        if restore_task and not restore_task.done() and restore_task is not asyncio.current_task():
            restore_task.cancel()
            await asyncio.gather(restore_task, return_exceptions=True)

        for guild_id in list(self._pending_restores):
            self._cancel_pending_restore(guild_id)

        active_sessions = []
        for guild in list(self.bot.guilds):
            player: lava_lyra.Player = guild.voice_client
            if not player:
                continue

            try:
                snapshot = self._build_music_snapshot(guild, player)
                snapshot_saved = False
                if snapshot:
                    snapshot_saved = set_server_config(guild.id, MUSIC_SAVED_STATE_KEY, snapshot)
                    if not snapshot_saved:
                        log("Failed to save music playback state", level=logging.ERROR, module_name="Music", guild=guild)
                active_sessions.append((guild, player, snapshot_saved))
            except Exception as e:
                log(f"Error building shutdown music snapshot: {e}", level=logging.ERROR, module_name="Music", guild=guild)
                active_sessions.append((guild, player, False))

        # 所有 guild 都完成同步寫入後，才開始任何網路通知或播放器清理。
        for guild, player, snapshot_saved in active_sessions:
            session = get_session(guild.id)
            if session is not None:
                session.closing = True
            try:
                await player.stop()
                await player.destroy()
            except Exception as e:
                log(f"Failed to clean up player on shutdown: {e}", level=logging.WARNING, module_name="Music", guild=guild)
            if session is not None:
                try:
                    await self._teardown(guild.id, reason="shutdown", session=session, restore_hint=snapshot_saved)
                except Exception as e:
                    log(f"Failed to send shutdown music notification: {e}", level=logging.WARNING, module_name="Music", guild=guild)

        # 播放都收掉之後：取消授權流程，並在時限內清除所有聽眾的活動狀態
        await self._presence_shutdown()

    # ========== Discord 事件 ==========

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        """語音狀態變化：自動離開計時器、擁有者交接與跳過投票。"""
        async with i18n.guild_scope(member.guild.id):
            await self._on_voice_state_update_impl(member, before, after)

    async def _on_voice_state_update_impl(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        guild = member.guild
        guild_id = guild.id
        # 任何伺服器的語音變化都要記：同一帳號同時只會在一個語音頻道，避免舊事件蓋掉新的活動
        self._presence_note_voice(member, after)

        if member.id == self._bot_user_id():
            if before.channel and not after.channel:
                log("Bot left the voice channel", module_name="Music", guild=guild)
                session = get_session(guild_id)
                if session is not None and session.closing:
                    return  # 我們自己發起的斷線，由 _disconnect 收尾
                player = guild.voice_client
                if player:
                    try:
                        await player.stop()
                    except Exception:
                        pass
                    try:
                        await player.destroy()
                    except Exception:
                        pass
                await self._teardown(guild_id, reason="disconnected", announce=session is not None)
            elif before.channel and after.channel and before.channel.id != after.channel.id:
                # 機器人被移到其他頻道（player.channel 可能還沒更新，以 after.channel 為準）
                player = guild.voice_client
                session = get_session(guild_id)
                if player is None:
                    return
                humans = self._human_members(after.channel)
                if humans:
                    self._cancel_empty_channel_timer(guild_id)
                elif guild_id not in leave_timers:
                    leave_timers[guild_id] = asyncio.create_task(self._auto_leave_after_timeout(guild_id, player))
                if session is not None and not session.closing:
                    session.skip_votes.clear()
                    owner_here = any(getattr(human, "id", None) == session.owner_id for human in humans)
                    if session.owner_id is not None and not owner_here:
                        self._start_owner_grace(guild, session)
                    self._schedule_panel(guild_id)
                    # 聽眾換成新頻道裡的人（player.channel 可能還沒更新）
                    self._presence_sync(guild_id, channel=after.channel)
                    self._presence_offer_intro(guild_id)
            return

        player: lava_lyra.Player = guild.voice_client
        if not player or not player.channel:
            return

        channel_id = player.channel.id
        was_in = bool(before.channel and before.channel.id == channel_id)
        now_in = bool(after.channel and after.channel.id == channel_id)
        if not was_in and not now_in:
            return

        if not self._human_members(player.channel):
            if guild_id not in leave_timers:
                leave_timers[guild_id] = asyncio.create_task(self._auto_leave_after_timeout(guild_id, player))
                log("Started the 5-minute auto-leave timer", module_name="Music", guild=guild)
        elif guild_id in leave_timers:
            self._cancel_empty_channel_timer(guild_id)
            log("Cancelled the auto-leave timer", module_name="Music", guild=guild)

        session = get_session(guild_id)
        if session is None or session.closing or getattr(member, "bot", False):
            return

        # 加入、離開、拒聽、取消拒聽都會改變聽眾名單
        self._presence_sync(guild_id)

        if now_in and not was_in:
            # 加入正在播放的頻道也算開始收聽
            self._presence_offer_intro(guild_id, (member.id,))
            if session.owner_id is None:
                self._set_owner(guild, session, member, notice="music.notice.owner_claimed_auto")
            elif session.owner_id == member.id:
                task = session.owner_task
                session.owner_task = None
                if task is not None and not task.done():
                    task.cancel()
        elif was_in and not now_in:
            session.skip_votes.discard(member.id)
            if session.owner_id == member.id:
                self._start_owner_grace(guild, session)

        await self._check_vote_threshold(guild, session, player)
        self._schedule_panel(guild_id)

    async def _check_vote_threshold(self, guild, session: MusicSession, player) -> None:
        """有人離開或拒聽後重算票數，達標就跳過。"""
        if not session.skip_votes or session.radio_station:
            return
        current = getattr(player, "current", None)
        if current is None:
            return
        pool = self._vote_pool(player)
        votes = session.skip_votes & pool
        session.skip_votes = votes
        if votes and len(votes) >= self._votes_required(len(pool)):
            async with self._lock_for(guild.id):
                if getattr(player, "current", None) is current and not session.closing:
                    await self._skip_current(guild, player, session)

    @commands.Cog.listener()
    async def on_lyra_track_start(self, player: lava_lyra.Player, track: Optional[lava_lyra.Track]):
        """當音樂開始播放時"""
        if not player:
            return
        async with i18n.guild_scope(player.guild.id):
            await self._on_lyra_track_start_impl(player, track)

    async def _on_lyra_track_start_impl(self, player: lava_lyra.Player, track: Optional[lava_lyra.Track]):
        guild = player.guild
        session = get_session(guild.id)
        if session is None or not self._current_playback(guild, player, session):
            return
        await self._confirm_restore_started(player, track)
        if not self._current_playback(guild, player, session):
            return
        session.skip_votes.clear()
        session.track_started_at = time.time()
        session.halted = False
        self._leave_idle(session)
        if session.radio_station is None and track is None:
            log("Received TrackStart without a track", level=logging.WARNING, module_name="Music", guild=guild)
            return
        self._schedule_panel(guild.id, repost=True)
        current = getattr(player, "current", None)
        anchor = self._presence_anchors.get(guild.id)
        if current is not None and (anchor is None or anchor[0] is not current):
            # 不是經由 _play_track 開始的歌（_play_track 已記下起點）：從頭開始
            self._presence_anchor(guild.id, current, 0)
        # 換歌、循環、自動播放、還原都會走到這裡；幾秒後再用 Lavalink 回報的位置校正一次
        self._presence_sync(guild.id, settle=True)
        self._presence_offer_intro(guild.id)

    @commands.Cog.listener()
    async def on_lyra_track_exception(self, player: lava_lyra.Player, track: Optional[lava_lyra.Track], exception: Any):
        if not player or getattr(player.guild, "voice_client", player) is not player:
            return
        error = str(exception) if exception else "Unknown Lavalink track exception"
        session = get_session(player.guild.id)
        if session is not None and not session.closing:
            session.last_error = _truncate(error, 200)
        pending = self._pending_restores.get(player.guild.id)
        if pending and pending.player is player:
            pending.error = error
        log(f"Lavalink track exception: {error}", level=logging.ERROR, module_name="Music", guild=player.guild)
        if pending and pending.player is player:
            async with i18n.guild_scope(player.guild.id):
                await self._fail_pending_restore(player)

    @commands.Cog.listener()
    async def on_lyra_track_stuck(self, player: lava_lyra.Player, track: Optional[lava_lyra.Track], threshold: Any):
        if not player:
            return
        async with i18n.guild_scope(player.guild.id):
            await self._on_lyra_track_stuck_impl(player, track, threshold)

    async def _on_lyra_track_stuck_impl(self, player: lava_lyra.Player, track: Optional[lava_lyra.Track], threshold: Any):
        guild = player.guild
        log(f"Track stuck for {threshold} ms", level=logging.WARNING, module_name="Music", guild=guild)
        session = get_session(guild.id)
        if session is None or track is None or not self._current_playback(guild, player, session):
            return
        async with self._lock_for(guild.id):
            if (not self._current_playback(guild, player, session)
                    or session.radio_station or getattr(player, "current", None) is not track):
                return
            session.set_notice("music.notice.track_stuck", title=_track_title(track, 60))
            if not await self._play_next(guild, player, session):
                try:
                    await player.stop()
                except Exception:
                    pass

    @commands.Cog.listener()
    async def on_lyra_track_end(self, player: lava_lyra.Player, track: Optional[lava_lyra.Track], reason: Optional[str]):
        """當音樂結束播放時"""
        if not player:
            return
        async with i18n.guild_scope(player.guild.id):
            await self._on_lyra_track_end_impl(player, track, reason)

    async def _on_lyra_track_end_impl(self, player: lava_lyra.Player, track: Optional[lava_lyra.Track], reason: Optional[str]):
        guild = player.guild
        guild_id = guild.id
        reason_str = str(reason) if reason else ""
        reason_key = _normalize_reason(reason_str)
        log(f"Track ended with reason: {reason_str}", module_name="Music", guild=guild)

        if reason_key.endswith("loadfailed") and await self._fail_pending_restore(player):
            return

        session = get_session(guild_id)
        if session is None or not self._current_playback(guild, player, session):
            return  # 已被換掉的播放器（例如還原改用其他節點重試）送來的遲到事件

        try:
            if session.radio_station:
                station = self._get_station(session.radio_station)
                if station and not reason_key.endswith(("stopped", "replaced", "cleanup")):
                    await self._recover_radio_stream(guild, player, session, station)
                return

            # stopped / replaced / cleanup 由觸發它們的指令自己處理下一步
            if reason_key.endswith("finished"):
                async with self._lock_for(guild_id):
                    if (not self._current_playback(guild, player, session)
                            or session.radio_station or getattr(player, "current", None) is not None):
                        return
                    session.consecutive_failures = 0
                    session.tracks_played += 1
                    await self._advance(guild, player, session, finished=track)
                return

            if reason_key.endswith("loadfailed"):
                async with self._lock_for(guild_id):
                    if (not self._current_playback(guild, player, session)
                            or session.radio_station or getattr(player, "current", None) is not None):
                        return
                    log(f"Track failed to load: {session.last_error or 'unknown error'}", level=logging.WARNING, module_name="Music", guild=guild)
                    await self._handle_track_failure(guild, player, session, track)
        finally:
            # 播完、跳過到沒有下一首、停止都會經過這裡（已離開伺服器鎖）：
            # player.current 此時是下一首或 None，同步後隊列播完就會清除活動狀態
            if self._current_playback(guild, player, session):
                self._presence_sync(guild_id)

    # ========== 操作前置檢查 ==========

    def _dj_error(self, session: MusicSession) -> Reply:
        owner = f"<@{session.owner_id}>" if session.owner_id else t("music.panel.no_owner")
        return _fail("not_dj", t("music.err.dj_only", owner=owner))

    def _radio_error(self, session: MusicSession, key: str = "music.err.radio_mode_active") -> Reply:
        station = self._get_station(session.radio_station)
        return _fail("radio", t(key, station=station.display_name if station else str(session.radio_station)))

    def _control_context(self, guild, member, *, need_dj: bool = False, allow_radio: bool = True, allow_admin_remote: bool = False):
        """回傳 (session, player, actor, error)；error 不為 None 時操作應直接回覆它。"""
        player = getattr(guild, "voice_client", None)
        session = get_session(guild.id)
        if player is None or getattr(player, "channel", None) is None or session is None or session.closing:
            return None, None, None, _fail("no_session", t("music.err.no_player"))
        actor = self._resolve_actor(guild, member, session, player)
        if not actor.in_channel and not (allow_admin_remote and actor.is_admin):
            if getattr(getattr(member, "voice", None), "channel", None) is None:
                return session, player, actor, _fail("not_in_voice", t("music.err.join_voice"))
            return session, player, actor, _fail("wrong_channel", t("music.err.same_voice_channel"))
        if not allow_radio and session.radio_station:
            return session, player, actor, self._radio_error(session)
        if need_dj and not actor.is_dj:
            return session, player, actor, self._dj_error(session)
        return session, player, actor, None

    def _precheck_add(self, guild, member, *, lookup_only: bool = False) -> Optional[Reply]:
        """點歌前檢查：語音頻道、電台模式、點歌鎖定與加入權限。"""
        voice_channel = getattr(getattr(member, "voice", None), "channel", None)
        if voice_channel is None:
            return _fail("not_in_voice", t("music.err.join_voice_to_play"))
        player = getattr(guild, "voice_client", None)
        session = get_session(guild.id)
        if player is not None and getattr(player, "channel", None) is not None:
            if voice_channel.id != player.channel.id:
                return _fail("wrong_channel", t("music.err.same_voice_channel"))
            if session is not None and not session.closing:
                if session.radio_station:
                    return self._radio_error(session)
                if lookup_only and session.owner_id is None:
                    # The first listener to actually enqueue will claim this session. Searching isn't a claim.
                    return None
                actor = self._resolve_actor(guild, member, session, player)
                if session.locked and not actor.is_dj:
                    owner = f"<@{session.owner_id}>" if session.owner_id else t("music.panel.no_owner")
                    return _fail("locked", t("music.err.session_locked", owner=owner))
            return None
        error = self._voice_restore_error(guild, voice_channel)
        if error:
            return _fail("cannot_join", t("music.err.cannot_join", reason=error))
        return None

    async def _connect(self, guild, voice_channel, *, node=None):
        if node is None or not getattr(node, "_available", False):
            nodes = self._available_nodes()
            node = nodes[0] if nodes else None
        if node is None:
            return None, _fail("no_node", t("music.err.no_node"))
        try:
            player = await voice_channel.connect(cls=partial(lava_lyra.Player, node=node), self_deaf=True)
        except Exception as e:
            log(f"Failed to connect to voice: {e}", level=logging.WARNING, module_name="Music", guild=guild)
            return None, _fail("connect_failed", t("music.err.connect_failed", error=_truncate(str(e), 200)))
        if isinstance(voice_channel, discord.StageChannel):
            try:
                await guild.me.edit(suppress=False)
            except Exception:
                pass
        return player, None

    def _queue_eta(self, session: MusicSession, player) -> Optional[int]:
        """現在加到隊列尾端的歌大約多久後開始播放（毫秒）；無法估計時回傳 None。"""
        current = getattr(player, "current", None)
        if current is None:
            return 0
        if session.loop_mode == LoopMode.TRACK or _is_stream(current) or any(_is_stream(track) for track in session.queue):
            return None
        rate = _player_rate(player)
        remaining = max(0, _track_length(current) - _player_position(player, current))
        return int((remaining + session.queue.total_length()) / rate)

    @staticmethod
    def _can_post(channel, guild) -> bool:
        """機器人能不能在這個頻道發訊息；無法判斷時當作可以。"""
        if channel is None or not hasattr(channel, "send"):
            return False
        permissions_for = getattr(channel, "permissions_for", None)
        me = getattr(guild, "me", None)
        if not callable(permissions_for) or me is None:
            return True
        try:
            permissions = permissions_for(me)
        except Exception:
            return True
        if not getattr(permissions, "view_channel", True):
            return False
        if isinstance(channel, discord.Thread):
            return bool(getattr(permissions, "send_messages_in_threads", True))
        return bool(getattr(permissions, "send_messages", True))

    def _panel_channel_for(self, guild, channel, voice_channel=None):
        """播放面板要放的頻道：優先用下指令的頻道，不能發言時改用語音頻道的文字聊天。"""
        if self._can_post(channel, guild):
            return channel
        if voice_channel is not None and self._can_post(voice_channel, guild):
            return voice_channel
        return channel

    # ========== 點歌 ==========

    async def op_play(self, guild, member, channel, query: str, *, ack: AckCallback = _noop) -> Reply:
        query = (query or "").strip()
        if not query or not self._check_valid_query(query):
            return _fail("invalid_query", t("music.err.invalid_query"))
        error = self._precheck_add(guild, member)
        if error:
            return error
        await ack()
        player = getattr(guild, "voice_client", None)
        try:
            results, node = await self._load_tracks(query, preferred=getattr(player, "node", None))
        except LookupError:
            return _fail("no_node", t("music.err.no_node"))
        except Exception as e:
            log(f"Search & play error: {e}", level=logging.ERROR, module_name="Music", guild=guild)
            return _fail("search_failed", t("music.err.search_failed", error=_truncate(str(e), 200)))
        tracks, playlist = self._unpack_results(results)
        if not tracks:
            return _fail("no_results", t("music.err.no_results", query=_escape(_truncate(query, 100))))
        return await self._enqueue_tracks(guild, member, channel, tracks, node=node, playlist=playlist)

    @staticmethod
    def _is_direct_query(query: str) -> bool:
        """網址或已帶搜尋前綴的查詢會直接播放，不顯示搜尋結果選單。"""
        query = (query or "").strip()
        return _is_http_url(query) or bool(re.match(r"^[a-z]{2,10}search:", query))

    async def op_search(self, guild, member, channel, query: str, *, ack: AckCallback = _noop) -> Reply:
        """搜尋並列出結果讓使用者挑選；從自動完成選到的網址則直接播放。"""
        query = (query or "").strip()
        if not query or not self._check_valid_query(query):
            return _fail("invalid_query", t("music.err.invalid_query"))
        if self._is_direct_query(query):
            return await self.op_play(guild, member, channel, query, ack=ack)
        tracks, node, error = await self.search_track_candidates(guild, member, query, ack=ack)
        if error:
            return error
        view = MusicSearchView(
            self,
            guild.id,
            user_id=getattr(member, "id", 0),
            query=query,
            tracks=tracks,
            node=node,
            text_channel=channel,
        )
        return Reply(view=view, private=True)

    async def search_track_candidates(self, guild, member, query: str, *, limit: int = SEARCH_RESULT_LIMIT, ack: AckCallback = _noop):
        """Keyword lookup shared by the Discord picker and AI; never connect or enqueue here."""
        error = self._precheck_add(guild, member, lookup_only=True)
        if error:
            return [], None, error
        await ack()
        player = getattr(guild, "voice_client", None)
        try:
            results, node = await self._load_tracks(f"ytsearch:{query}", preferred=getattr(player, "node", None))
        except LookupError:
            return [], None, _fail("no_node", t("music.err.no_node"))
        except Exception as e:
            log(f"Search error: {e}", level=logging.ERROR, module_name="Music", guild=guild)
            return [], None, _fail("search_failed", t("music.err.search_failed", error=_truncate(str(e), 200)))
        tracks, _ = self._unpack_results(results, all_results=True)
        tracks = tracks[:limit]
        if not tracks:
            return [], None, _fail("no_results", t("music.err.no_results", query=_escape(_truncate(query, 100))))
        return tracks, node, None

    async def enqueue_tracks(self, guild, member, channel, tracks: list, *, node=None, playlist=None, expected_voice_id=None) -> Reply:
        async with self._lock_for(guild.id):
            if expected_voice_id is not None and getattr(getattr(member.voice, "channel", None), "id", None) != expected_voice_id:
                return _fail("wrong_channel", t("music.err.same_voice_channel"))
            error = self._precheck_add(guild, member)
            if error:
                return error
            player = getattr(guild, "voice_client", None)
            if player is None or getattr(player, "channel", None) is None:
                player, error = await self._connect(guild, member.voice.channel, node=node)
                if error:
                    return error
            session = get_session(guild.id)
            if session is None or session.closing:
                session = self._create_session(
                    guild,
                    owner=member,
                    text_channel=self._panel_channel_for(guild, channel, getattr(player, "channel", None)),
                )
            elif session.text_channel is None and channel is not None:
                session.text_channel = self._panel_channel_for(guild, channel, getattr(player, "channel", None))

            room = MAX_QUEUE_SIZE - len(session.queue)
            if room <= 0:
                return _fail("queue_full", t("music.err.queue_full", limit=MAX_QUEUE_SIZE))
            accepted = list(tracks[:room])
            dropped = len(tracks) - len(accepted)
            for track in accepted:
                _set_requester(track, member)

            eta_ms = self._queue_eta(session, player)
            position = len(session.queue) + 1
            was_idle = getattr(player, "current", None) is None
            session.queue.extend(accepted)
            started = False
            if was_idle:
                session.consecutive_failures = 0
                session.halted = False
                started = await self._play_next(guild, player, session)
            self._schedule_panel(guild.id)

        if started:
            position -= 1
        return Reply(
            content=t("music.search.done", count=len(accepted)),
            view=self._build_added_view(
                member,
                accepted,
                playlist=playlist,
                position=position,
                eta_ms=None if started and position == 0 else eta_ms,
                dropped=dropped,
            ),
            data={"added": len(accepted)},
        )

    async def _enqueue_tracks(self, guild, member, channel, tracks: list, *, node=None, playlist=None) -> Reply:
        """Backward-compatible internal name; AI uses enqueue_tracks after candidate validation."""
        return await self.enqueue_tracks(guild, member, channel, tracks, node=node, playlist=playlist)

    async def op_recommend(self, guild, member, count: int = 5, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, allow_radio=False)
        if error:
            return error
        if session.locked and not actor.is_dj:
            owner = f"<@{session.owner_id}>" if session.owner_id else t("music.panel.no_owner")
            return _fail("locked", t("music.err.session_locked", owner=owner))
        seed = getattr(player, "current", None) or (session.history[-1] if session.history else None)
        if seed is None:
            return _fail("nothing_playing", t("music.err.no_player"))
        try:
            count = max(1, min(int(count or 5), 10))
        except (TypeError, ValueError):
            count = 5
        await ack()
        try:
            results = await asyncio.wait_for(player.get_recommendations(track=seed), timeout=RECOMMEND_TIMEOUT_SECONDS)
        except Exception as e:
            log(f"Recommend-tracks error: {e}", level=logging.ERROR, module_name="Music", guild=guild)
            return _fail("recommend_failed", t("music.err.recommend_failed", error=_truncate(str(e), 200)))
        async with self._lock_for(guild.id):
            # A remote lookup can finish after the listener leaves or the owner locks requests.
            if session.closing or get_session(guild.id) is not session or guild.voice_client is not player:
                return _fail("no_session", t("music.err.no_player"))
            error = self._precheck_add(guild, member)
            if error:
                return error
            limit = min(count, MAX_QUEUE_SIZE - len(session.queue))
            picks = self._fresh_recommendations(session, player, results, seed=seed, limit=limit) if limit > 0 else []
            if not picks:
                return _fail("no_recommendations", t("music.err.no_similar_recommendations"))
            for track in picks:
                _set_requester(track, member)
            session.queue.extend(picks)
            if getattr(player, "current", None) is None:
                await self._play_next(guild, player, session)
        self._schedule_panel(guild.id)
        return Reply(
            content=t("music.recommend.title", count=len(picks)),
            view=self._build_recommend_view(seed, picks, member),
            refresh=True,
            data={"added": len(picks)},
        )

    def _precheck_radio(self, guild, member, station: RadioStation) -> Optional[Reply]:
        voice_channel = getattr(getattr(member, "voice", None), "channel", None)
        if voice_channel is None:
            return _fail("not_in_voice", t("music.err.join_voice_to_radio"))
        player = getattr(guild, "voice_client", None)
        session = get_session(guild.id)
        if player is not None and getattr(player, "channel", None) is not None:
            if voice_channel.id != player.channel.id:
                return _fail("wrong_channel", t("music.err.same_voice_channel"))
            if session is not None and not session.closing:
                actor = self._resolve_actor(guild, member, session, player)
                if not actor.is_dj:
                    return self._dj_error(session)
                if session.radio_station == station.key:
                    return Reply(content=t("music.msg.radio_already", station=station.display_name), private=True)
        else:
            reason = self._voice_restore_error(guild, voice_channel)
            if reason:
                return _fail("cannot_join", t("music.err.cannot_join", reason=reason))
        return None

    async def op_radio(self, guild, member, channel, station_key: str, *, ack: AckCallback = _noop) -> Reply:
        station = self._get_station(station_key)
        if station is None:
            return _fail("invalid_station", t("music.err.unsupported_radio_station"))
        error = self._precheck_radio(guild, member, station)
        if error:
            return error
        await ack()
        created = False
        failure: Optional[Reply] = None
        async with self._lock_for(guild.id):
            # The member, player or session owner may have changed while waiting for the lock.
            error = self._precheck_radio(guild, member, station)
            if error:
                return error
            voice_channel = member.voice.channel
            player = getattr(guild, "voice_client", None)
            if player is None or getattr(player, "channel", None) is None:
                player, error = await self._connect(guild, voice_channel)
                if error:
                    return error
                created = True
            session = get_session(guild.id)
            if session is None or session.closing:
                session = self._create_session(
                    guild,
                    owner=member,
                    text_channel=self._panel_channel_for(guild, channel, voice_channel),
                )
                channel = session.text_channel
            elif session.text_channel is not None:
                channel = session.text_channel
            previous_station = session.radio_station
            current = getattr(player, "current", None)
            try:
                await self._activate_radio_mode(guild, channel, player, station)
                if current is not None and not previous_station:
                    self._push_history(session, current)
            except Exception as e:
                log(f"Failed to switch radio mode: {e}", level=logging.ERROR, module_name="Music", guild=guild)
                failure = _fail("radio_failed", t("music.err.radio_switch_failed", station=station.display_name, error=_truncate(str(e), 200)))
                still_playing = getattr(player, "current", None) is not None
                # 換台失敗但舊的串流還在播：維持原本的電台；否則回到一般模式等待點歌
                session.radio_station = previous_station if still_playing else None
                if not created and not still_playing:
                    self._enter_idle(guild, session)
                elif not created:
                    self._schedule_panel(guild.id)
        if failure is not None:
            if created:
                await self._disconnect(guild, reason=None, announce=False)
            return failure
        return Reply(content=t("music.msg.radio_switched", station=station.display_name), refresh=True)

    # ========== 播放控制 ==========

    async def op_pause(self, guild, member, pause: Optional[bool] = None, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True)
        if error:
            return error
        if getattr(player, "current", None) is None:
            return _fail("nothing_playing", t("music.err.no_player"))
        paused = bool(getattr(player, "is_paused", False))
        target = (not paused) if pause is None else bool(pause)
        if target and paused:
            return _fail("already_paused", t("music.err.already_paused"))
        if not target and not paused:
            return _fail("not_paused", t("music.err.not_paused"))
        await ack()
        current = getattr(player, "current", None)
        position = self._presence_position(guild.id, player, current, paused=paused)
        try:
            await player.set_pause(target)
        except Exception as e:
            key = "music.err.pause_failed" if target else "music.err.resume_failed"
            return _fail("failed", t(key, error=_truncate(str(e), 200)))
        self._schedule_panel(guild.id)
        # 繼續播放後 player.position 會把暫停的時間也算進去，先用暫停當下的位置
        self._presence_anchor(guild.id, current, position, paused=target)
        self._presence_sync(guild.id, settle=not target)
        return Reply(content=t("music.msg.paused") if target else t("music.msg.resumed"), refresh=True)

    async def op_stop(self, guild, member, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True, allow_admin_remote=True)
        if error:
            if error.code == "not_dj":
                error.content = f"{error.content}\n{t('music.err.stop_vote_hint')}"
            return error
        channel_id = player.channel.id
        await ack()
        async with self._lock_for(guild.id):
            if (not self._current_playback(guild, player, session)
                    or getattr(getattr(player, "channel", None), "id", None) != channel_id):
                return _fail("no_session", t("music.err.session_changed"))
            actor = guild.get_member(member.id) or member
            _, _, _, error = self._control_context(guild, actor, need_dj=True, allow_admin_remote=True)
            if error:
                return error
            await self._disconnect(guild, reason="stopped", actor_id=member.id)
        return Reply(content=t("music.msg.stopped"))

    async def op_skip(self, guild, member, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member)
        if error:
            return error
        if session.radio_station:
            return self._radio_error(session, "music.err.radio_no_skip")
        current = getattr(player, "current", None)
        if current is None and session.queue.is_empty:
            return _fail("nothing_playing", t("music.err.nothing_to_skip"))
        member_id = getattr(member, "id", None)
        is_requester = current is not None and _requester_id(current) == member_id
        if not (actor.is_dj or is_requester):
            pool = self._vote_pool(player)
            if member_id not in pool:
                return _fail("cannot_vote", t("music.err.vote_deafened"))
            session.skip_votes.add(member_id)
            votes = len(session.skip_votes & pool)
            required = self._votes_required(len(pool))
            if votes < required:
                self._schedule_panel(guild.id)
                return Reply(
                    content=t("music.msg.vote_added", user=f"<@{member_id}>", votes=votes, required=required),
                    code="vote",
                    refresh=True,
                    notify=True,
                    data={"votes": votes, "required": required},
                )
        await ack()
        async with self._lock_for(guild.id):
            if session.closing:
                return _fail("no_session", t("music.err.no_player"))
            if getattr(player, "current", None) is not current:
                return Reply(content=t("music.msg.skip_raced"), refresh=True)
            skipped = await self._skip_current(guild, player, session)
        if skipped is None:
            return Reply(content=t("music.msg.queue_resumed"), refresh=True)
        return Reply(content=t("music.msg.skipped", user=f"<@{member_id}>", title=_track_title(skipped)), refresh=True)

    async def op_previous(self, guild, member, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True, allow_radio=False)
        if error:
            return error
        if not session.history:
            return _fail("no_history", t("music.err.no_history"))
        await ack()
        async with self._lock_for(guild.id):
            if not session.history or session.closing:
                return _fail("no_history", t("music.err.no_history"))
            previous = session.history.pop()
            # 隊列循環時播完的歌也會被放回隊列尾；改從歷史播放就要拿掉那份，否則會重複
            looped_index = session.queue.index_of(previous) if session.loop_mode == LoopMode.QUEUE else -1
            if looped_index >= 0:
                session.queue.remove_at(looped_index)
            current = getattr(player, "current", None)
            if current is not None:
                session.queue.add_front(current)
            if not await self._play_track(guild, player, session, previous):
                if current is not None and session.queue.index_of(current) == 0:
                    session.queue.get()
                if looped_index >= 0:
                    session.queue.insert(min(looped_index, len(session.queue)), previous)
                session.history.append(previous)
                return _fail("failed", t("music.err.previous_failed"))
        self._schedule_panel(guild.id)
        return Reply(content=t("music.msg.previous", title=_track_title(previous)), refresh=True)

    async def op_loop(self, guild, member, mode: LoopMode | str | None = None, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True)
        if error:
            return error
        if session.radio_station:
            return self._radio_error(session, "music.err.radio_no_loop")
        if isinstance(mode, str):
            if mode.upper() not in LoopMode.__members__:
                return _fail("invalid", t("music.err.invalid_loop_mode"))
            mode = LoopMode[mode.upper()]
        new_mode = LOOP_CYCLE[session.loop_mode] if mode is None else mode
        session.loop_mode = new_mode
        self._schedule_panel(guild.id)
        return Reply(content=t("music.msg.loop_set", mode=f"{LOOP_ICONS[new_mode]} {t(LOOP_LABEL_KEYS[new_mode])}"), refresh=True)

    async def op_volume(self, guild, member, level: Optional[int] = None, *, delta: Optional[int] = None, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member)
        if error:
            return error
        current = int(getattr(player, "volume", 100) or 0)
        if level is None and delta is None:
            return Reply(content=t("music.msg.volume_current", level=current), private=True)
        if not actor.is_dj:
            return self._dj_error(session)
        if delta is not None:
            target = max(0, min(100, current + delta))
        else:
            if not 0 <= int(level) <= 100:
                return _fail("invalid", t("music.err.volume_range"))
            target = int(level)
        if target != current:
            await ack()
            try:
                await player.set_volume(target)
            except Exception as e:
                return _fail("failed", t("music.err.volume_failed", error=_truncate(str(e), 200)))
            self._schedule_panel(guild.id)
        return Reply(content=t("music.msg.volume_set", level=target), refresh=True)

    async def op_seek(self, guild, member, value: str, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True, allow_radio=False)
        if error:
            return error
        current = getattr(player, "current", None)
        if current is None:
            return _fail("nothing_playing", t("music.err.no_player"))
        if _is_stream(current) or not getattr(current, "is_seekable", False):
            return _fail("not_seekable", t("music.err.not_seekable"))
        parsed = _parse_timestamp(value)
        if parsed is None:
            return _fail("invalid", t("music.err.invalid_time"))
        amount, direction = parsed
        position = _player_position(player, current)
        target = max(0, position + direction * amount) if direction else amount
        length = _track_length(current)
        if length and target >= length:
            return _fail("invalid", t("music.err.seek_out_of_range", length=_fmt_duration(length)))
        await ack()
        try:
            await player.seek(target)
        except Exception as e:
            return _fail("failed", t("music.err.seek_failed", error=_truncate(str(e), 200)))
        self._schedule_panel(guild.id)
        self._presence_anchor(guild.id, current, target, paused=bool(getattr(player, "is_paused", False)))
        self._presence_sync(guild.id, settle=True)
        return Reply(content=t("music.msg.seeked", position=_fmt_duration(target), length=_fmt_duration(length)), refresh=True)

    async def op_filter(self, guild, member, preset: str, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True)
        if error:
            return error
        if preset not in FILTER_PRESETS:
            return _fail("invalid", t("music.err.invalid_filter"))
        await ack()
        current = getattr(player, "current", None)
        paused = bool(getattr(player, "is_paused", False))
        position = self._presence_position(guild.id, player, current, paused=paused) if current is not None else 0
        try:
            await self._apply_filter_preset(player, preset)
        except Exception as e:
            log(f"Failed to apply filter {preset}: {e}", level=logging.WARNING, module_name="Music", guild=guild)
            return _fail("failed", t("music.err.filter_failed", error=_truncate(str(e), 200)))
        session.filter_preset = preset
        self._schedule_panel(guild.id)
        # 變速（Nightcore、Vaporwave）會改變剩餘時間：以切換當下的位置重新計算
        self._presence_anchor(guild.id, current, position, paused=paused)
        self._presence_sync(guild.id, settle=True)
        if preset == "off":
            return Reply(content=t("music.msg.filter_off"), refresh=True)
        return Reply(content=t("music.msg.filter_set", filter=f"{FILTER_EMOJIS.get(preset, '')} {t(FILTER_LABEL_KEYS[preset])}"), refresh=True)

    async def op_autoplay(self, guild, member, enabled: Optional[bool] = None, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True, allow_radio=False)
        if error:
            return error
        session.autoplay = (not session.autoplay) if enabled is None else bool(enabled)
        if session.autoplay and getattr(player, "current", None) is None and session.queue.is_empty and session.history:
            await ack()
            async with self._lock_for(guild.id):
                if getattr(player, "current", None) is None and not session.closing:
                    await self._play_next(guild, player, session)
        self._schedule_panel(guild.id)
        return Reply(content=t("music.msg.autoplay_on") if session.autoplay else t("music.msg.autoplay_off"), refresh=True)

    # ========== 隊列管理 ==========

    @staticmethod
    def _resolve_queue_index(session: MusicSession, *, position: Optional[int] = None, track=None) -> Optional[int]:
        if track is not None:
            index = session.queue.index_of(track)
            return index if index >= 0 else None
        if position is None:
            return None
        try:
            index = int(position) - 1
        except (TypeError, ValueError):
            return None
        return index if 0 <= index < len(session.queue) else None

    def _position_error(self, session: MusicSession, track=None) -> Reply:
        if track is not None:
            return _fail("not_found", t("music.err.track_not_in_queue"))
        if session.queue.is_empty:
            return _fail("queue_empty", t("music.err.queue_empty"))
        return _fail("invalid", t("music.err.invalid_position", count=len(session.queue)))

    async def op_shuffle(self, guild, member, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True, allow_radio=False)
        if error:
            return error
        if len(session.queue) < 2:
            return _fail("queue_short", t("music.err.queue_too_short"))
        # 下面四個隊列操作都是同步的，中間沒有 await，不需要等伺服器鎖；
        # 鎖可能被自動播放的推薦請求佔住十幾秒，等它會讓互動逾時。
        session.queue.shuffle()
        self._schedule_panel(guild.id)
        return Reply(content=t("music.msg.queue_shuffled"), refresh=True)

    async def op_clear(self, guild, member, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True, allow_radio=False)
        if error:
            return error
        if session.queue.is_empty:
            return _fail("queue_empty", t("music.err.queue_empty"))
        count = len(session.queue)
        session.queue.clear()
        self._schedule_panel(guild.id)
        return Reply(content=t("music.msg.queue_cleared", count=count), refresh=True)

    async def op_remove(self, guild, member, *, position: Optional[int] = None, track=None, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, allow_radio=False)
        if error:
            return error
        index = self._resolve_queue_index(session, position=position, track=track)
        if index is None:
            return self._position_error(session, track)
        target = session.queue[index]
        if not actor.is_dj and _requester_id(target) != getattr(member, "id", None):
            return _fail("not_dj", t("music.err.remove_not_allowed"))
        session.queue.remove_at(index)
        self._schedule_panel(guild.id)
        return Reply(content=t("music.msg.removed", title=_track_title(target), position=index + 1), refresh=True)

    async def op_move(self, guild, member, *, position: Optional[int] = None, track=None, target: int = 1, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True, allow_radio=False)
        if error:
            return error
        index = self._resolve_queue_index(session, position=position, track=track)
        if index is None:
            return self._position_error(session, track)
        try:
            new_index = max(0, min(len(session.queue) - 1, int(target) - 1))
        except (TypeError, ValueError):
            return self._position_error(session)
        moved = session.queue.move(index, new_index)
        self._schedule_panel(guild.id)
        return Reply(content=t("music.msg.moved", title=_track_title(moved), position=new_index + 1), refresh=True)

    async def op_jump(self, guild, member, *, position: Optional[int] = None, track=None, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True, allow_radio=False)
        if error:
            return error
        if self._resolve_queue_index(session, position=position, track=track) is None:
            return self._position_error(session, track)
        await ack()
        async with self._lock_for(guild.id):
            index = self._resolve_queue_index(session, position=position, track=track)
            if index is None or session.closing:
                return self._position_error(session, track)
            prefix = session.queue.peek(index + 1)
            chosen = prefix[-1]
            current = getattr(player, "current", None)
            failures = session.consecutive_failures
            if not await self._play_track(guild, player, session, chosen):
                # A failed manual jump is not a failure of the automatic queue.
                session.consecutive_failures = failures
                self._schedule_panel(guild.id)
                return _fail("failed", t("music.err.jump_failed"))

            # Queue edits intentionally don't acquire the playback lock. If a
            # user reordered/cleared it during play(), don't drop unrelated tracks.
            if len(session.queue) > index and all(a is b for a, b in zip(prefix, session.queue)):
                skipped = session.queue.pop_front(index)
                session.queue.get()
            else:
                skipped = []
                chosen_index = session.queue.index_of(chosen)
                if chosen_index >= 0:
                    session.queue.remove_at(chosen_index)
            if current is not None:
                self._push_history(session, current)
            if session.loop_mode == LoopMode.QUEUE:
                if current is not None:
                    session.queue.add(current)
                session.queue.extend(skipped)
            session.consecutive_failures = 0
        self._schedule_panel(guild.id)
        return Reply(content=t("music.msg.jumped", title=_track_title(chosen), count=len(skipped)), refresh=True)

    # ========== 擁有者 ==========

    async def op_claim(self, guild, member, *, ack: AckCallback = _noop) -> Reply:
        player = getattr(guild, "voice_client", None)
        session = get_session(guild.id)
        if player is None or getattr(player, "channel", None) is None or session is None or session.closing:
            return _fail("no_session", t("music.err.no_player"))
        if not self._member_in_channel(member, player):
            return _fail("wrong_channel", t("music.err.same_voice_channel"))
        member_id = getattr(member, "id", None)
        if session.owner_id == member_id:
            return _fail("already_owner", t("music.err.already_owner"))
        if session.owner_id is not None and self._owner_present(session, player) and not self._is_admin(member):
            return _fail("owner_present", t("music.err.owner_still_here", owner=f"<@{session.owner_id}>"))
        self._set_owner(guild, session, member, notice="music.notice.owner_claimed")
        return Reply(content=t("music.msg.claimed"), refresh=True)

    async def op_transfer(self, guild, member, target, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member)
        if error:
            return error
        if not (actor.is_owner or actor.is_admin):
            return self._dj_error(session)
        if target is None:
            return _fail("invalid", t("music.err.transfer_not_in_channel"))
        if getattr(target, "bot", False):
            return _fail("invalid", t("music.err.transfer_bot"))
        target_member = target
        if getattr(target, "voice", None) is None:
            getter = getattr(guild, "get_member", None)
            target_member = getter(getattr(target, "id", 0)) if callable(getter) else None
        if target_member is None or not self._member_in_channel(target_member, player):
            return _fail("invalid", t("music.err.transfer_not_in_channel"))
        if session.owner_id == target_member.id:
            return _fail("invalid", t("music.err.transfer_already_owner"))
        notice = "music.notice.owner_transferred" if session.owner_id is not None else "music.notice.owner_claimed"
        self._set_owner(guild, session, target_member, notice=notice)
        return Reply(content=t("music.msg.transferred", user=f"<@{target_member.id}>"), refresh=True)

    async def op_lock(self, guild, member, enabled: Optional[bool] = None, *, ack: AckCallback = _noop) -> Reply:
        session, player, actor, error = self._control_context(guild, member, need_dj=True)
        if error:
            return error
        session.locked = (not session.locked) if enabled is None else bool(enabled)
        self._schedule_panel(guild.id)
        return Reply(content=t("music.msg.locked") if session.locked else t("music.msg.unlocked"), refresh=True)

    # ========== 檢視 ==========

    def _queue_reply(self, guild, member, *, private: bool) -> Reply:
        session = get_session(guild.id)
        player = getattr(guild, "voice_client", None)
        if session is None or session.closing or player is None:
            return _fail("no_session", t("music.err.no_player"))
        station = self._get_station(session.radio_station)
        if station is not None:
            view = discord.ui.LayoutView(timeout=None)
            container = discord.ui.Container(accent_colour=COLOR_RADIO)
            self._panel_radio_block(container, station, player, allow_media=True)
            container.add_item(discord.ui.TextDisplay(f"-# {t('music.queue.radio_hint')}"))
            view.add_item(container)
            return Reply(view=view, private=private)
        return Reply(view=MusicQueueView(self, guild.id, user_id=getattr(member, "id", 0)), private=private)

    async def op_now_playing(self, guild, member, channel, *, ack: AckCallback = _noop) -> Reply:
        """把播放面板重新放到最下方（必要時搬到目前的頻道）；不在語音頻道的人只拿到唯讀快照。"""
        session = get_session(guild.id)
        player = getattr(guild, "voice_client", None)
        if session is None or session.closing or player is None or getattr(player, "channel", None) is None:
            return _fail("no_session", t("music.err.no_player"))
        actor = self._resolve_actor(guild, member, session, player)
        target = channel if channel is not None else session.text_channel
        if not (actor.in_channel or actor.is_admin) or not self._can_post(target, guild):
            return Reply(view=self._build_panel_view(guild, session, player, controls=False), private=True)
        if getattr(target, "id", None) != getattr(session.text_channel, "id", None):
            self._move_panel(session, target)
        session.panel_repost = True
        session.panel_dirty = True
        await ack()
        await self._refresh_panel_now(guild.id)
        return Reply(content=t("music.msg.panel_moved"), code="panel", private=True)

    def _session_info_reply(self, guild) -> Reply:
        session = get_session(guild.id)
        player = getattr(guild, "voice_client", None)
        if session is None or session.closing or player is None:
            return _fail("no_session", t("music.err.no_player"))
        return Reply(view=self._build_session_info_view(guild, session, player), private=True)

    async def op_lyrics(self, guild, member, query: Optional[str] = None, *, ack: AckCallback = _noop) -> Reply:
        player = getattr(guild, "voice_client", None)
        session = get_session(guild.id)
        track = getattr(player, "current", None) if player is not None else None
        query = (query or "").strip()
        title = artist = None
        if not query:
            if session is not None and session.radio_station:
                info = self._get_radio_info(session.radio_station)
                title, artist = info.get("title"), info.get("artist")
                track = None
                if not title:
                    return _fail("no_target", t("music.err.no_lyrics_target"))
            elif track is None:
                return _fail("no_target", t("music.err.no_lyrics_target"))
        else:
            track = None
        await ack()
        try:
            lyrics = await self._fetch_lyrics(player, track, title=title, artist=artist, query=query or None)
        except Exception as e:
            log(f"Lyrics lookup failed: {type(e).__name__}: {e}", level=logging.WARNING, module_name="Music", guild=guild)
            return _fail("lyrics_failed", t("music.err.lyrics_failed"))
        if not lyrics:
            return _fail("lyrics_not_found", t("music.err.lyrics_not_found"))
        if lyrics.get("instrumental"):
            return Reply(content=t("music.lyrics.instrumental", title=_escape(_truncate(lyrics.get("title"), 80))), private=True)
        return Reply(view=MusicLyricsView(self, user_id=getattr(member, "id", 0), lyrics=lyrics), private=True)

    @staticmethod
    def _lyrics_terms(track) -> tuple[str, Optional[str]]:
        title = LYRICS_NOISE_RE.sub("", str(getattr(track, "title", "") or ""))
        title = re.sub(r"\s{2,}", " ", title).strip(" -|·")
        artist = LYRICS_AUTHOR_NOISE_RE.sub("", str(getattr(track, "author", "") or "")).strip()
        for separator in (" - ", " – ", " — ", " | ", "｜"):
            if separator in title:
                left, right = title.split(separator, 1)
                if left.strip() and right.strip():
                    artist, title = left.strip(), right.strip()
                break
        return title.strip(), (artist or None)

    @staticmethod
    def _node_lyrics_text(lyrics) -> Optional[str]:
        if lyrics is None:
            return None
        text = getattr(lyrics, "text", None)
        if text and str(text).strip():
            return str(text).strip()
        lines = getattr(lyrics, "lines", None) or []
        joined = "\n".join(str(getattr(line, "text", "") or "") for line in lines).strip()
        return joined or None

    @staticmethod
    def _pick_lyrics_record(results, duration_ms: Optional[int]):
        if not isinstance(results, list):
            return None
        candidates = [
            record for record in results
            if isinstance(record, dict) and (record.get("plainLyrics") or record.get("syncedLyrics") or record.get("instrumental"))
        ]
        if not candidates:
            return None
        target = (duration_ms or 0) / 1000
        if target > 0:
            def score(record):
                try:
                    diff = abs(float(record.get("duration") or 0) - target)
                except (TypeError, ValueError):
                    diff = 9999.0
                return (diff > 3, bool(record.get("instrumental")), diff)
            candidates.sort(key=score)
        return candidates[0]

    async def _lrclib_request(self, path: str, params: dict[str, Any]):
        http = await self._get_http_session()
        async with http.get(
            f"{LRCLIB_BASE_URL}{path}",
            params=params,
            headers={"Lrclib-Client": LRCLIB_CLIENT_NAME},
            timeout=aiohttp.ClientTimeout(total=LYRICS_TIMEOUT_SECONDS),
        ) as response:
            if response.status == 404:
                return None
            response.raise_for_status()
            return await response.json(content_type=None)

    async def _fetch_lyrics(self, player, track=None, *, title=None, artist=None, query=None) -> Optional[dict[str, Any]]:
        """先問節點（若節點有歌詞外掛），再查 LRCLIB。"""
        duration_ms = None
        if track is not None:
            node = getattr(player, "node", None)
            if getattr(player, "current", None) is track and getattr(node, "lyrics_enabled", False):
                try:
                    node_lyrics = await asyncio.wait_for(player.fetch_lyrics(), timeout=LYRICS_TIMEOUT_SECONDS)
                except Exception:
                    node_lyrics = None
                text = self._node_lyrics_text(node_lyrics)
                if text:
                    return {
                        "title": getattr(track, "title", "") or "",
                        "artist": getattr(track, "author", "") or "",
                        "text": text,
                        "source": getattr(node_lyrics, "provider", None) or getattr(node_lyrics, "source_name", None) or "Lavalink",
                    }
            title, artist = self._lyrics_terms(track)
            duration_ms = _track_length(track)

        record = None
        if title and artist:
            params: dict[str, Any] = {"track_name": title, "artist_name": artist}
            seconds = round((duration_ms or 0) / 1000)
            if 1 <= seconds <= 3600:
                params["duration"] = seconds
            record = await self._lrclib_request("/get", params)
        if not record:
            search = query or " ".join(part for part in (artist, title) if part)
            if not search:
                return None
            record = self._pick_lyrics_record(await self._lrclib_request("/search", {"q": search}), duration_ms)
        if not isinstance(record, dict):
            return None
        text = record.get("plainLyrics") or _strip_lrc(record.get("syncedLyrics") or "")
        instrumental = bool(record.get("instrumental"))
        if not text and not instrumental:
            return None
        return {
            "title": record.get("trackName") or title or query or "",
            "artist": record.get("artistName") or artist or "",
            "text": text or "",
            "source": "LRCLIB",
            "instrumental": instrumental and not text,
        }

    # ========== 網頁 API（Explore） ==========

    async def api_action(self, guild, member, action: str, data: Any = None) -> Reply:
        """Explore 網頁控制用；呼叫端依 Reply.ok / Reply.code 轉成 HTTP 回應。"""
        if member is None:
            return _fail("no_member", "member not found")
        if action in ("pause", "play"):
            reply = await self.op_pause(guild, member, action == "pause")
            if reply.code in ("already_paused", "not_paused"):
                return Reply(content=reply.content)  # 網頁按鈕重複點擊時視為成功
            return reply
        if action == "next":
            return await self.op_skip(guild, member)
        if action == "seek":
            try:
                seconds = max(0, int(data))
            except (TypeError, ValueError):
                return _fail("invalid", "seek requires integer seconds")
            return await self.op_seek(guild, member, str(seconds))
        if action == "recommend":
            try:
                count = max(1, min(int(data or 5), 10))
            except (TypeError, ValueError):
                count = 5
            return await self.op_recommend(guild, member, count)
        if action == "stop":
            return await self.op_stop(guild, member)
        return _fail("invalid_action", f"unknown action: {action}")

    def get_status(self, guild) -> dict[str, Any]:
        """給 AI 工具等外部模組讀取的播放狀態摘要。"""
        session = get_session(guild.id)
        player = getattr(guild, "voice_client", None)
        status: dict[str, Any] = {
            "connected": bool(player and getattr(player, "channel", None)),
            "voice_channel": getattr(getattr(player, "channel", None), "name", None),
            "has_session": session is not None and not session.closing,
        }
        if session is None:
            return status
        status.update({
            "owner_id": session.owner_id,
            "loop_mode": session.loop_mode.name,
            "radio_mode": session.radio_station,
            "autoplay": session.autoplay,
            "locked": session.locked,
            "filter": session.filter_preset,
            "volume": getattr(player, "volume", None) if player else None,
            "paused": bool(getattr(player, "is_paused", False)) if player else False,
            "queue_length": len(session.queue),
            "history_length": len(session.history),
            "tracks_played": session.tracks_played,
        })
        return status

    # ========== 繪製 ==========

    def _requester_label(self, track) -> Optional[str]:
        requester_id = _requester_id(track)
        if requester_id is None:
            return None
        if requester_id == self._bot_user_id():
            return f"♾️ {t('music.panel.autoplay')}"
        return f"<@{requester_id}>"

    def _panel_progress_text(self, player, track, *, paused: bool) -> str:
        meta: list[str] = []
        if _is_stream(track):
            line = f"🔴 **{t('music.panel.live')}**"
        else:
            length = _track_length(track)
            position = _player_position(player, track)
            line = f"`{_fmt_duration(position)}` {_progress_bar(position, length)} `{_fmt_duration(length)}`"
            if not paused and length > 0:
                remaining = max(0.0, (length - position) / _player_rate(player) / 1000)
                ends_at = f"<t:{int(time.time() + remaining)}:R>"
                meta.append(t("music.panel.ends", time=ends_at))
        if paused:
            meta.append(t("music.panel.paused_hint"))
        requester = self._requester_label(track)
        if requester:
            meta.append(t("music.panel.requested_by", user=requester))
        return line + (f"\n-# {' · '.join(meta)}" if meta else "")

    def _panel_track_block(self, container, session: MusicSession, player, track, *, allow_media: bool) -> None:
        paused = bool(getattr(player, "is_paused", False))
        state = t("music.panel.state_paused") if paused else t("music.panel.state_playing")
        source = _source_label(track)
        header = f"-# {'⏸️' if paused else '🎶'} {state}" + (f" · {source}" if source else "")
        author = _track_author(track)
        title_block = f"### {_track_link(track, 90)}" + (f"\n{author}" if author else "")
        progress = self._panel_progress_text(player, track, paused=paused)
        artwork = _artwork(track) if allow_media else None
        if artwork:
            container.add_item(discord.ui.Section(header, title_block, progress, accessory=discord.ui.Thumbnail(artwork)))
        else:
            container.add_item(discord.ui.TextDisplay(f"{header}\n{title_block}\n{progress}"))

    def _panel_radio_block(self, container, station: RadioStation, player, *, allow_media: bool) -> None:
        info = self._get_radio_info(station.key)
        paused = bool(getattr(player, "is_paused", False))
        header = f"-# 📻 {t('music.panel.state_radio')} · {_escape(station.display_name)}"
        if paused:
            header += f" · ⏸️ {t('music.panel.state_paused')}"
        title = info.get("title") or info.get("display")
        if title:
            url = info.get("url") or station.website
            label = _escape(_truncate(title, 90))
            title_line = f"### [{label}]({url})" if _is_http_url(url) else f"### {label}"
        else:
            title_line = f"### {t('music.value.fetching_radio_info')}"
        details = [
            _escape(_truncate(value, 80))
            for value in (info.get("artist"), info.get("album"))
            if value
        ]
        body = title_line + (f"\n{' · '.join(details)}" if details else "")
        meta = []
        if info.get("listeners") is not None:
            meta.append(t("music.panel.radio_listeners", count=info["listeners"]))
        if info.get("progress_text"):
            meta.append(_escape(info["progress_text"]))
        footer = f"-# {' · '.join(meta) if meta else _escape(station.source)}"
        artwork = _media_url(info.get("thumbnail")) or _media_url(station.image)
        if allow_media and artwork:
            container.add_item(discord.ui.Section(header, body, footer, accessory=discord.ui.Thumbnail(artwork)))
        else:
            container.add_item(discord.ui.TextDisplay(f"{header}\n{body}\n{footer}"))

    def _panel_idle_block(self, container, session: MusicSession) -> None:
        if session.halted:
            lines = [
                f"-# ⚠️ {t('music.panel.state_halted')}",
                f"### {t('music.panel.halted_title')}",
                t("music.panel.halted_body"),
            ]
        else:
            lines = [
                f"-# ⏹️ {t('music.panel.state_idle')}",
                f"### {t('music.panel.idle_title')}",
                t("music.panel.idle_body"),
            ]
        if session.idle_deadline:
            leave_at = f"<t:{int(session.idle_deadline)}:R>"
            lines.append(f"-# {t('music.panel.idle_leave', time=leave_at)}")
        container.add_item(discord.ui.TextDisplay("\n".join(lines)))

    def _panel_status_text(self, session: MusicSession, player, *, radio: bool) -> str:
        volume = int(getattr(player, "volume", 100) or 0)
        chips = []
        if not radio:
            chips.append(f"{LOOP_ICONS[session.loop_mode]} {t(LOOP_LABEL_KEYS[session.loop_mode])}")
        chips.append(f"🔊 {volume}%")
        if session.filter_preset != "off":
            chips.append(f"{FILTER_EMOJIS.get(session.filter_preset, '🎛️')} {t(FILTER_LABEL_KEYS[session.filter_preset])}")
        if session.autoplay and not radio:
            chips.append(f"♾️ {t('music.panel.autoplay_on')}")
        if session.locked:
            chips.append(f"🔒 {t('music.panel.locked')}")
        owner = f"<@{session.owner_id}>" if session.owner_id else t("music.panel.no_owner")
        listeners = len(self._human_members(getattr(player, "channel", None)))
        people = f"👑 {owner} · 👥 {t('music.panel.listeners', count=listeners)}"
        return f"{' · '.join(chips)}\n{people}"

    def _panel_up_next_text(self, session: MusicSession) -> str:
        heading = f"**{t('music.panel.up_next')}**"
        if session.queue.is_empty:
            hint = t("music.panel.queue_empty_autoplay") if session.autoplay else t("music.panel.queue_empty")
            return f"{heading}\n-# {hint}"
        lines = [heading]
        for index, track in enumerate(session.queue.peek(UP_NEXT_PREVIEW), 1):
            lines.append(f"`{index}.` {_track_link(track, 55)} · `{_fmt_duration(_track_length(track))}`")
        footer = []
        extra = len(session.queue) - UP_NEXT_PREVIEW
        if extra > 0:
            footer.append(t("music.panel.more_tracks", count=extra))
        footer.append(t("music.panel.queue_total", count=len(session.queue), duration=_fmt_duration(session.queue.total_length())))
        lines.append(f"-# {' · '.join(footer)}")
        return "\n".join(lines)

    def _panel_rows(self, view: MusicPanelView, session: MusicSession, player, station: Optional[RadioStation]) -> list:
        track = getattr(player, "current", None)
        paused = bool(getattr(player, "is_paused", False))
        volume = int(getattr(player, "volume", 100) or 0)
        pause_button = _make_button(
            emoji="▶️" if paused else "⏸️",
            style=discord.ButtonStyle.success if paused else discord.ButtonStyle.primary,
            disabled=track is None,
            callback=view.action("pause"),
        )
        stop_button = _make_button(emoji="⏹️", style=discord.ButtonStyle.danger, callback=view.action("stop"))
        volume_down = _make_button(emoji="🔉", disabled=volume <= 0, callback=view.action("vol_down"))
        volume_up = _make_button(emoji="🔊", disabled=volume >= 100, callback=view.action("vol_up"))
        menu = self._panel_menu(view, session, track, radio=station is not None)

        rows = []
        if station is not None:
            rows.append(discord.ui.ActionRow(pause_button, stop_button, volume_down, volume_up, menu))
            select = discord.ui.Select(options=[
                discord.SelectOption(
                    label=_truncate(other.display_name, 100),
                    value=other.key,
                    emoji="📻",
                    description=_truncate(t(other.genre_key), 100) if other.genre_key else None,
                    default=other.key == station.key,
                )
                for other in RADIO_STATIONS.values()
            ])
            select.callback = view.select_station(select)
            rows.append(discord.ui.ActionRow(select))
        else:
            votes = 0
            required = 0
            if track is not None and session.skip_votes:
                pool = self._vote_pool(player)
                votes = len(session.skip_votes & pool)
                required = self._votes_required(len(pool))
            rows.append(discord.ui.ActionRow(
                _make_button(emoji="⏮️", disabled=not session.history, callback=view.action("prev")),
                pause_button,
                _make_button(
                    emoji="⏭️",
                    label=f"{votes}/{required}" if votes else None,
                    disabled=track is None and session.queue.is_empty,
                    callback=view.action("skip"),
                ),
                stop_button,
                _make_button(
                    emoji=LOOP_ICONS[session.loop_mode],
                    style=discord.ButtonStyle.success if session.loop_mode != LoopMode.OFF else discord.ButtonStyle.secondary,
                    callback=view.action("loop"),
                ),
            ))
            rows.append(discord.ui.ActionRow(
                _make_button(emoji="🔀", disabled=len(session.queue) < 2, callback=view.action("shuffle")),
                volume_down,
                volume_up,
                _make_button(emoji="📜", label=t("music.btn.queue"), callback=view.action("queue")),
                menu,
            ))
        return rows

    def _panel_menu(self, view: MusicPanelView, session: MusicSession, track, *, radio: bool) -> discord.ui.OverflowMenu:
        """面板最後一顆「⋯」：較少用的動作收在這裡（整個選單最多 8 項）。"""
        def item(action: str, label: str, emoji: str, description: Optional[str] = None, disabled: bool = False):
            entry = discord.ui.OverflowMenuActionItem(
                label=label,
                emoji=emoji,
                description=_truncate(description, 100) if description else None,
                disabled=disabled,
            )
            entry.callback = view.action(action)
            return entry

        playback = [item("filter", t("music.menu.filter"), "🎛️", t(FILTER_LABEL_KEYS.get(session.filter_preset, "music.filter.off")))]
        if not radio:
            playback = [
                item("lyrics", t("music.btn.lyrics"), "🎤", disabled=track is None),
                item(
                    "autoplay",
                    t("music.menu.autoplay_off") if session.autoplay else t("music.menu.autoplay_on"),
                    "♾️",
                    t("music.menu.autoplay_desc"),
                ),
                *playback,
            ]
        return discord.ui.OverflowMenu(
            discord.ui.OverflowMenuGroup(*playback),
            discord.ui.OverflowMenuGroup(
                item(
                    "lock",
                    t("music.menu.unlock") if session.locked else t("music.menu.lock"),
                    "🔓" if session.locked else "🔒",
                    t("music.menu.lock_desc"),
                ),
                item("claim", t("music.menu.claim"), "👑"),
                item("transfer", t("music.menu.transfer"), "🤝"),
                item("info", t("music.menu.info"), "ℹ️"),
                label=t("music.menu.session"),
            ),
        )

    def _build_panel_view(self, guild, session: MusicSession, player, *, allow_media: bool = True, controls: bool = True) -> MusicPanelView:
        view = MusicPanelView(self, guild.id)
        track = getattr(player, "current", None)
        station = self._get_station(session.radio_station)
        paused = bool(getattr(player, "is_paused", False))
        if station is not None:
            colour = COLOR_RADIO
        elif track is None:
            colour = COLOR_WARN if session.halted else COLOR_IDLE
        else:
            colour = COLOR_PAUSED if paused else COLOR_PLAYING
        container = discord.ui.Container(accent_colour=colour)

        if station is not None:
            self._panel_radio_block(container, station, player, allow_media=allow_media)
        elif track is not None:
            self._panel_track_block(container, session, player, track, allow_media=allow_media)
        else:
            self._panel_idle_block(container, session)

        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(discord.ui.TextDisplay(self._panel_status_text(session, player, radio=station is not None)))

        extra = []
        notice = session.active_notice()
        if notice:
            extra.append(f"-# {t(notice[0], **notice[1])}")
        if track is not None and station is None and session.skip_votes:
            pool = self._vote_pool(player)
            votes = len(session.skip_votes & pool)
            if votes:
                extra.append(f"-# 🗳️ {t('music.panel.votes', votes=votes, required=self._votes_required(len(pool)))}")
        if extra:
            container.add_item(discord.ui.TextDisplay("\n".join(extra)))

        if station is None:
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(self._panel_up_next_text(session)))

        if controls:
            for row in self._panel_rows(view, session, player, station):
                container.add_item(row)
        view.add_item(container)
        return view

    def _build_final_view(self, session: MusicSession, reason: Optional[str], *, actor_id: Optional[int] = None, restore_hint: bool = False) -> discord.ui.LayoutView:
        view = discord.ui.LayoutView(timeout=None)
        container = discord.ui.Container(accent_colour=COLOR_IDLE)
        title_key = FINAL_REASON_KEYS.get(reason or "", "music.final.generic")
        lines = [f"-# ⏹️ {t('music.final.header')}", f"### {t(title_key)}"]
        if reason == "stopped" and actor_id:
            lines.append(t("music.final.stopped_by", user=f"<@{actor_id}>"))
        if reason == "shutdown" and restore_hint:
            lines.append(t("music.final.restore_hint"))
        elapsed = _fmt_duration((time.time() - session.created_at) * 1000)
        stats = t("music.final.stats", count=session.tracks_played, duration=elapsed)
        if session.owner_id:
            stats += f" · 👑 <@{session.owner_id}>"
        lines.append(f"-# {stats}")
        container.add_item(discord.ui.TextDisplay("\n".join(lines)))
        view.add_item(container)
        return view

    def _build_added_view(self, member, tracks: list, *, playlist=None, position: int = 1, eta_ms: Optional[int] = None, dropped: int = 0) -> discord.ui.LayoutView:
        view = discord.ui.LayoutView(timeout=None)
        container = discord.ui.Container(accent_colour=COLOR_ADDED)
        member_id = getattr(member, "id", None)
        source_url = None
        footer = []
        if isinstance(member_id, int):
            footer.append(t("music.added.requested_by", user=f"<@{member_id}>"))
        if eta_ms:
            footer.append(t("music.added.eta", time=f"<t:{int(time.time() + eta_ms / 1000)}:R>"))
        if dropped:
            footer.append(t("music.added.dropped", count=dropped, limit=MAX_QUEUE_SIZE))

        if playlist is not None or len(tracks) > 1:
            header = f"-# 📋 {t('music.added.playlist_header')}"
            name = getattr(playlist, "name", None) if playlist is not None else None
            playlist_url = getattr(playlist, "uri", None) if playlist is not None else None
            if name:
                label = _escape(_truncate(name, 90))
                title = f"### [{label}]({playlist_url})" if _is_http_url(playlist_url) and ")" not in playlist_url else f"### {label}"
            else:
                title = f"### {t('music.added.tracks_title', count=len(tracks))}"
            total = sum(_track_length(track) for track in tracks)
            lines = [t("music.added.playlist_summary", count=len(tracks), duration=_fmt_duration(total))]
            for index, track in enumerate(tracks[:3], 1):
                lines.append(f"`{index}.` {_track_link(track, 55)} · `{_fmt_duration(_track_length(track))}`")
            if len(tracks) > 3:
                lines.append(f"-# {t('music.panel.more_tracks', count=len(tracks) - 3)}")
            body = "\n".join(lines)
            artwork = _media_url(getattr(playlist, "thumbnail", None)) if playlist is not None else None
            if not artwork:
                artwork = _artwork(tracks[0]) if tracks else None
        else:
            track = tracks[0]
            if position <= 0:
                header = f"-# ▶️ {t('music.added.now_playing')}"
            else:
                header = f"-# ✅ {t('music.added.queued', position=position)}"
            # Keep emoji and other track metadata out of Discord's masked-link label.
            title = f"### {_track_title(track, 90)}"
            try:
                source_url = _media_url(getattr(track, "uri", None))
            except ValueError:
                source_url = None
            meta = [part for part in (_track_author(track), f"`{_fmt_duration(_track_length(track))}`" if not _is_stream(track) else f"🔴 {t('music.panel.live')}") if part]
            body = " · ".join(meta)
            artwork = _artwork(track)

        text_footer = f"-# {' · '.join(footer)}" if footer else ""
        if artwork:
            children = [header, f"{title}\n{body}"]
            if text_footer:
                children.append(text_footer)
            container.add_item(discord.ui.Section(*children, accessory=discord.ui.Thumbnail(artwork)))
        else:
            container.add_item(discord.ui.TextDisplay("\n".join(part for part in (header, title, body, text_footer) if part)))
        if source_url and len(source_url) <= 512:
            container.add_item(discord.ui.ActionRow(discord.ui.Button(
                style=discord.ButtonStyle.link,
                label=t("music.btn.open_track_source"),
                url=source_url,
            )))
        view.add_item(container)
        return view

    def _build_recommend_view(self, seed, picks: list, member) -> discord.ui.LayoutView:
        view = discord.ui.LayoutView(timeout=None)
        container = discord.ui.Container(accent_colour=COLOR_INFO)
        lines = [
            f"-# 🎯 {t('music.recommend.header')}",
            f"### {t('music.recommend.title', count=len(picks))}",
            t("music.recommend.based_on", title=_track_link(seed, 60)),
        ]
        for index, track in enumerate(picks, 1):
            lines.append(f"`{index}.` {_track_link(track, 55)} · `{_fmt_duration(_track_length(track))}`")
        member_id = getattr(member, "id", None)
        if isinstance(member_id, int):
            lines.append(f"-# {t('music.added.requested_by', user=f'<@{member_id}>')}")
        text = "\n".join(lines)
        artwork = _artwork(seed)
        if artwork:
            container.add_item(discord.ui.Section(text, accessory=discord.ui.Thumbnail(artwork)))
        else:
            container.add_item(discord.ui.TextDisplay(text))
        view.add_item(container)
        return view

    def _build_session_info_view(self, guild, session: MusicSession, player) -> discord.ui.LayoutView:
        view = discord.ui.LayoutView(timeout=None)
        container = discord.ui.Container(accent_colour=COLOR_INFO)
        lines = [f"## ℹ️ {t('music.session.info_title')}"]
        if session.owner_id:
            lines.append(t("music.session.info_owner", owner=f"<@{session.owner_id}>", since=f"<t:{int(session.owner_since)}:R>"))
        else:
            lines.append(t("music.session.info_no_owner"))
        voice = getattr(player, "channel", None)
        if voice is not None:
            lines.append(t("music.session.info_voice", channel=f"<#{voice.id}>", count=len(self._human_members(voice))))
        text_id = getattr(session.text_channel, "id", None)
        if isinstance(text_id, int):
            lines.append(t("music.session.info_text", channel=f"<#{text_id}>"))
        lines.append(t("music.session.info_started", time=f"<t:{int(session.created_at)}:R>", count=session.tracks_played))
        station = self._get_station(session.radio_station)
        if station is not None:
            lines.append(t("music.session.info_radio", station=_escape(station.display_name)))
        else:
            lines.append(t("music.session.info_queue", count=len(session.queue), duration=_fmt_duration(session.queue.total_length())))
        on, off = t("music.value.on"), t("music.value.off")
        settings = [
            f"{LOOP_ICONS[session.loop_mode]} {t(LOOP_LABEL_KEYS[session.loop_mode])}",
            f"🔊 {int(getattr(player, 'volume', 100) or 0)}%",
            f"{FILTER_EMOJIS.get(session.filter_preset, '🎛️')} {t(FILTER_LABEL_KEYS.get(session.filter_preset, 'music.filter.off'))}",
            f"♾️ {t('music.panel.autoplay')} {on if session.autoplay else off}",
            f"🔒 {t('music.panel.locked')} {on if session.locked else off}",
        ]
        lines.append(" · ".join(settings))
        node = getattr(player, "node", None)
        identifier = getattr(node, "_identifier", None)
        if identifier:
            lines.append(t("music.session.info_node", node=_escape(self.node_names.get(identifier, identifier))))
        lines.append(f"-# {t('music.session.info_rules')}")
        container.add_item(discord.ui.TextDisplay("\n".join(lines)))
        view.add_item(container)
        return view

    @staticmethod
    async def _measure_nodes(nodes: list) -> dict[str, tuple[Optional[float], Optional[float]]]:
        """量測節點延遲與健康度。

        lava_lyra 的 node.ping / node.health_score 是同步的 TCP 連線測試（最多卡 5 秒），
        而且 health_score 會再 ping 一次；這裡每個節點只量一次，丟到執行緒並行跑，
        避免整個 bot 的事件迴圈被卡住。
        """
        async def measure(node):
            try:
                latency = float(await asyncio.to_thread(lambda: node.latency))
            except Exception:
                return None, None
            try:
                health = float(node.health_monitor.get_health_score(latency, node.player_count))
            except Exception:
                health = None
            return latency, health

        targets = [(identifier, node) for identifier, node in nodes if getattr(node, "is_connected", False)]
        results = await asyncio.gather(*(measure(node) for _, node in targets))
        return {identifier: result for (identifier, _), result in zip(targets, results)}

    async def op_nodes(self, guild, *, ack: AckCallback = _noop) -> Reply:
        nodes = list(lava_lyra.NodePool._nodes.items())[:30]
        await ack()
        metrics = await self._measure_nodes(nodes)
        return Reply(view=self._build_nodes_view(guild, nodes, metrics), private=True)

    def _build_nodes_view(self, guild, nodes: list, metrics: dict) -> discord.ui.LayoutView:
        view = discord.ui.LayoutView(timeout=None)
        container = discord.ui.Container(accent_colour=COLOR_INFO)
        container.add_item(discord.ui.TextDisplay(f"## 🛰️ {t('music.nodes.title')}"))
        if not nodes:
            container.add_item(discord.ui.TextDisplay(t("music.nodes.none")))
        for identifier, node in nodes:
            name = _escape(self.node_names.get(identifier, identifier))
            connected = bool(getattr(node, "is_connected", False))
            players = dict(getattr(node, "players", None) or {})
            here = guild is not None and guild.id in players
            title = f"{'🟢' if connected else '🔴'} **{name}**"
            if here:
                title += f" · {t('music.nodes.current')}"
            if connected:
                latency, score = metrics.get(identifier, (None, None))
                ping = f"{round(latency, 1)} ms" if latency is not None else "N/A"
                health = f"{score:.0f}%" if score is not None else "N/A"
                playing = sum(1 for player in players.values() if getattr(player, "is_playing", False))
                active = sum(1 for player in players.values() if getattr(player, "is_connected", False))
                stats = t("music.nodes.stats", ping=ping, health=health, playing=playing, connected=active, total=len(players))
            else:
                stats = t("music.nodes.offline")
            container.add_item(discord.ui.TextDisplay(f"{title}\n-# {stats}"))
        view.add_item(container)
        return view

    def _render_queue_view(self, view: MusicQueueView, *, disabled: bool) -> None:
        guild = self.bot.get_guild(view.guild_id)
        session = get_session(view.guild_id)
        player = getattr(guild, "voice_client", None) if guild is not None else None
        container = discord.ui.Container(accent_colour=COLOR_INFO)
        if session is None or session.closing or player is None:
            container.add_item(discord.ui.TextDisplay(f"## 📜 {t('music.queue.title')}\n{t('music.err.no_player')}"))
            view.add_item(container)
            return

        queue = session.queue
        total = len(queue)
        pages = max(1, math.ceil(total / QUEUE_PAGE_SIZE))
        view.page = max(0, min(view.page, pages - 1))
        summary = t("music.queue.summary", count=total, duration=_fmt_duration(queue.total_length()))
        loop_text = f"{LOOP_ICONS[session.loop_mode]} {t(LOOP_LABEL_KEYS[session.loop_mode])}"
        container.add_item(discord.ui.TextDisplay(f"## 📜 {t('music.queue.title')}\n-# {summary} · {loop_text}"))

        current = getattr(player, "current", None)
        if current is not None:
            now = f"**{t('music.queue.now_playing')}**\n{_track_link(current, 70)}"
            if not _is_stream(current):
                now += f" · `{_fmt_duration(_player_position(player, current))} / {_fmt_duration(_track_length(current))}`"
            requester = self._requester_label(current)
            if requester:
                now += f" · {requester}"
            container.add_item(discord.ui.TextDisplay(now))
        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))

        start = view.page * QUEUE_PAGE_SIZE
        items = queue.peek(start + QUEUE_PAGE_SIZE)[start:]
        if items:
            def describe(link_titles: bool) -> str:
                lines = []
                for offset, track in enumerate(items):
                    label = _track_link(track, 60) if link_titles else f"**{_track_title(track, 60)}**"
                    line = f"`{start + offset + 1}.` {label} · `{_fmt_duration(_track_length(track))}`"
                    requester = self._requester_label(track)
                    if requester:
                        line += f" · {requester}"
                    lines.append(line)
                return "\n".join(lines)
            text = describe(True)
            if len(text) > 3000:
                text = describe(False)
            container.add_item(discord.ui.TextDisplay(text))
        else:
            container.add_item(discord.ui.TextDisplay(f"-# {t('music.queue.empty_hint')}"))
        container.add_item(discord.ui.TextDisplay(f"-# {t('music.queue.page', page=view.page + 1, pages=pages)}"))

        if not disabled:
            container.add_item(discord.ui.ActionRow(
                _make_button(emoji="◀️", disabled=view.page <= 0, callback=lambda interaction: view.change_page(interaction, -1)),
                _make_button(emoji="▶️", disabled=view.page >= pages - 1, callback=lambda interaction: view.change_page(interaction, 1)),
                _make_button(emoji="🔄", callback=view.refresh),
                _make_button(
                    emoji="🔀",
                    label=t("music.btn.shuffle"),
                    disabled=total < 2,
                    callback=lambda interaction: view.run_op(interaction, lambda: self.op_shuffle(interaction.guild, interaction.user)),
                ),
                _make_button(
                    emoji="🧹",
                    label=t("music.btn.clear"),
                    style=discord.ButtonStyle.danger,
                    disabled=total == 0,
                    callback=lambda interaction: view.run_op(interaction, lambda: self.op_clear(interaction.guild, interaction.user)),
                ),
            ))
            if items:
                options = []
                for offset, track in enumerate(items):
                    description = " · ".join(
                        part for part in (_truncate(getattr(track, "author", "") or "", 60), _fmt_duration(_track_length(track))) if part
                    )
                    options.append(discord.SelectOption(
                        label=_truncate(f"{start + offset + 1}. {_plain_title(track, 95)}", 100),
                        value=str(start + offset),
                        description=_truncate(description, 100) or None,
                    ))
                select = discord.ui.Select(placeholder=t("music.queue.select_placeholder"), options=options)
                select.callback = lambda interaction: view.pick_track(interaction, select)
                container.add_item(discord.ui.ActionRow(select))
        view.add_item(container)

    def _render_track_actions(self, view: QueueTrackView, *, disabled: bool) -> None:
        session = get_session(view.guild_id)
        track = view.track
        index = session.queue.index_of(track) if session is not None and not session.closing else -1
        container = discord.ui.Container(accent_colour=COLOR_INFO)
        meta = [part for part in (_track_author(track), f"`{_fmt_duration(_track_length(track))}`", self._requester_label(track)) if part]
        lines = [f"### {_track_link(track, 80)}", " · ".join(meta)]
        if view.result:
            lines.append(view.result)
        elif index >= 0:
            lines.append(f"-# {t('music.queue.position', position=index + 1)}")
        else:
            lines.append(f"-# {t('music.err.track_not_in_queue')}")
        text = "\n".join(lines)
        artwork = _artwork(track)
        if artwork:
            container.add_item(discord.ui.Section(text, accessory=discord.ui.Thumbnail(artwork)))
        else:
            container.add_item(discord.ui.TextDisplay(text))
        if not disabled and index >= 0:
            container.add_item(discord.ui.ActionRow(
                _make_button(emoji="▶️", label=t("music.btn.play_now"), style=discord.ButtonStyle.primary, callback=lambda interaction: view.run(interaction, "play")),
                _make_button(emoji="⏫", label=t("music.btn.play_next"), callback=lambda interaction: view.run(interaction, "next")),
                _make_button(emoji="🗑️", label=t("music.btn.remove"), style=discord.ButtonStyle.danger, callback=lambda interaction: view.run(interaction, "remove")),
            ))
        view.add_item(container)

    def _render_search_view(self, view: MusicSearchView, *, disabled: bool) -> None:
        container = discord.ui.Container(accent_colour=COLOR_INFO)
        lines = [f"## 🔎 {t('music.search.title')}", f"-# {_escape(_truncate(view.query, 80))}"]
        for index, track in enumerate(view.tracks, 1):
            parts = [f"`{index}.` {_track_link(track, 60)}"]
            author = _track_author(track, 30)
            if author:
                parts.append(author)
            parts.append(f"`{_fmt_duration(_track_length(track))}`")
            lines.append(" · ".join(parts))
        text = "\n".join(lines)
        if len(text) > 3200:
            text = "\n".join(lines[:2] + [
                f"`{index}.` **{_track_title(track, 60)}** · `{_fmt_duration(_track_length(track))}`"
                for index, track in enumerate(view.tracks, 1)
            ])
        container.add_item(discord.ui.TextDisplay(text))
        if view.result:
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(view.result))
        elif not disabled:
            options = []
            for index, track in enumerate(view.tracks):
                description = " · ".join(
                    part for part in (_truncate(getattr(track, "author", "") or "", 60), _fmt_duration(_track_length(track))) if part
                )
                options.append(discord.SelectOption(
                    label=_truncate(f"{index + 1}. {_plain_title(track, 95)}", 100),
                    value=str(index),
                    description=_truncate(description, 100) or None,
                ))
            select = discord.ui.Select(
                placeholder=t("music.search.placeholder"),
                min_values=1,
                max_values=len(options),
                options=options,
            )
            select.callback = lambda interaction: view.pick(interaction, select)
            container.add_item(discord.ui.ActionRow(select))
            container.add_item(discord.ui.ActionRow(_make_button(emoji="✖️", label=t("common.btn.cancel"), callback=view.cancel)))
        view.add_item(container)

    def _render_lyrics_view(self, view: MusicLyricsView, *, disabled: bool) -> None:
        lyrics = view.lyrics
        container = discord.ui.Container(accent_colour=COLOR_INFO)
        title = _escape(_truncate(lyrics.get("title") or "", 80))
        artist = _escape(_truncate(lyrics.get("artist") or "", 60))
        container.add_item(discord.ui.TextDisplay(f"## 🎤 {title}" + (f"\n{artist}" if artist else "")))
        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        page_text = view.pages[view.page] if view.pages else ""
        escaped = "\n".join(_escape(line) for line in page_text.splitlines())
        # 跳脫會讓字數變多，保險起見再截一次，避免超過 Components V2 的 4000 字上限
        container.add_item(discord.ui.TextDisplay(_truncate(escaped.strip(), 3400) or "…"))
        footer = [t("music.lyrics.source", source=_escape(lyrics.get("source") or "?"))]
        if len(view.pages) > 1:
            footer.append(t("music.queue.page", page=view.page + 1, pages=len(view.pages)))
        container.add_item(discord.ui.TextDisplay(f"-# {' · '.join(footer)}"))
        if not disabled and len(view.pages) > 1:
            container.add_item(discord.ui.ActionRow(
                _make_button(emoji="◀️", disabled=view.page <= 0, callback=lambda interaction: view.change_page(interaction, -1)),
                _make_button(emoji="▶️", disabled=view.page >= len(view.pages) - 1, callback=lambda interaction: view.change_page(interaction, 1)),
            ))
        view.add_item(container)

    # ========== 回覆與面板互動 ==========

    @staticmethod
    def _reply_payloads(reply: Reply) -> list[dict[str, Any]]:
        """先送卡片；Discord 以 400 拒絕時（例如封面網址）退回純文字，避免互動卡在「思考中」。"""
        text = {"content": reply.content or t("music.msg.done"), "allowed_mentions": NO_PINGS}
        if reply.view is None:
            return [text]
        return [{"view": reply.view, "allowed_mentions": NO_PINGS}, text]

    async def _send_interaction(self, interaction: discord.Interaction, reply: Reply, *, ephemeral: Optional[bool] = None):
        if ephemeral is None:
            ephemeral = (not reply.ok) or reply.private
        payloads = self._reply_payloads(reply)
        for attempt, kwargs in enumerate(payloads):
            message = None
            try:
                if interaction.response.is_done():
                    message = await interaction.followup.send(ephemeral=ephemeral, wait=True, **kwargs)
                else:
                    await interaction.response.send_message(ephemeral=ephemeral, **kwargs)
                    if "view" in kwargs and isinstance(reply.view, _OwnedView):
                        try:
                            message = await interaction.original_response()
                        except discord.HTTPException:
                            message = None
            except discord.NotFound:
                return None
            except discord.HTTPException as e:
                log(f"Failed to send a music reply: {e}", level=logging.WARNING, module_name="Music", guild=interaction.guild)
                if getattr(e, "status", None) == 400 and attempt + 1 < len(payloads):
                    continue
                return None
            if "view" in kwargs and isinstance(reply.view, _OwnedView) and message is not None:
                reply.view.message = message
            return message
        return None

    _followup = _send_interaction

    async def _send_ctx(self, ctx: commands.Context, reply: Reply):
        payloads = self._reply_payloads(reply)
        for attempt, kwargs in enumerate(payloads):
            try:
                message = await ctx.send(**kwargs)
            except discord.HTTPException as e:
                log(f"Failed to send a music reply: {e}", level=logging.WARNING, module_name="Music", guild=ctx.guild)
                if getattr(e, "status", None) == 400 and attempt + 1 < len(payloads):
                    continue
                return None
            if "view" in kwargs and isinstance(reply.view, _OwnedView):
                reply.view.message = message
            return message
        return None

    async def _safe(self, coro) -> Reply:
        try:
            return await coro
        except Exception as e:
            log(f"Music action failed: {type(e).__name__}: {e}", level=logging.ERROR, module_name="Music")
            return _fail("failed", t("music.err.action_failed", error=_truncate(str(e), 200)))

    async def _run_slash(self, interaction: discord.Interaction, op, *, ephemeral_defer: bool = False) -> None:
        """op(ack) -> Reply；檢查失敗時用私人訊息回覆，進入慢速操作前才 defer。"""
        async def ack():
            if not interaction.response.is_done():
                await interaction.response.defer(ephemeral=ephemeral_defer, thinking=True)

        reply = await self._safe(op(ack))
        await self._send_interaction(interaction, reply)
        if reply.ok:
            await self._presence_after_interaction(interaction)

    def _panel_dialog(self, guild, member, action: str) -> Reply:
        if action == "queue":
            return self._queue_reply(guild, member, private=True)
        if action == "info":
            return self._session_info_reply(guild)
        if action == "filter":
            session, player, actor, error = self._control_context(guild, member, need_dj=True)
            if error:
                return error
            return Reply(view=FilterPickerView(self, guild.id, user_id=member.id, current=session.filter_preset), private=True)
        session, player, actor, error = self._control_context(guild, member)
        if error:
            return error
        if not (actor.is_owner or actor.is_admin):
            return self._dj_error(session)
        return Reply(view=OwnerTransferView(self, guild.id, user_id=member.id), private=True)

    async def _run_panel_op(self, guild, member, channel, action: str) -> Reply:
        if action == "prev":
            return await self.op_previous(guild, member)
        if action == "pause":
            return await self.op_pause(guild, member, None)
        if action == "skip":
            return await self.op_skip(guild, member)
        if action == "stop":
            return await self.op_stop(guild, member)
        if action == "loop":
            return await self.op_loop(guild, member)
        if action == "shuffle":
            return await self.op_shuffle(guild, member)
        if action == "vol_down":
            return await self.op_volume(guild, member, delta=-VOLUME_STEP)
        if action == "vol_up":
            return await self.op_volume(guild, member, delta=VOLUME_STEP)
        if action == "autoplay":
            return await self.op_autoplay(guild, member)
        if action == "lock":
            return await self.op_lock(guild, member)
        if action == "claim":
            return await self.op_claim(guild, member)
        if action.startswith("radio:"):
            return await self.op_radio(guild, member, channel, action.removeprefix("radio:"))
        return _fail("invalid_action", t("music.err.action_failed", error=action))

    async def _handle_panel_action(self, interaction: discord.Interaction, view: MusicPanelView, action: str) -> None:
        guild = interaction.guild
        member = interaction.user
        if guild is None:
            return
        try:
            if action in ("queue", "info", "filter", "transfer"):
                await self._send_interaction(interaction, self._panel_dialog(guild, member, action), ephemeral=True)
                return
            if action == "lyrics":
                await interaction.response.defer(ephemeral=True, thinking=True)
                reply = await self._safe(self.op_lyrics(guild, member))
                await self._send_interaction(interaction, reply, ephemeral=True)
                return
            await interaction.response.defer()
            reply = await self._safe(self._run_panel_op(guild, member, interaction.channel, action))
            if reply.ok and reply.refresh:
                await self._refresh_panel_now(guild.id)
            elif action.startswith("radio:"):
                self._schedule_panel(guild.id)  # 沒切換成功，選單要退回目前的電台
            if reply.content and (not reply.ok or reply.notify):
                await self._send_interaction(interaction, reply, ephemeral=True)
        except discord.NotFound:
            return
        except Exception as e:
            log(f"Music panel action '{action}' failed: {type(e).__name__}: {e}", level=logging.ERROR, module_name="Music", guild=guild)
            try:
                await self._send_interaction(interaction, _fail("failed", t("music.err.action_failed", error=_truncate(str(e), 200))), ephemeral=True)
            except Exception:
                pass

    def _move_panel(self, session: MusicSession, channel) -> None:
        """把播放面板改到新的文字頻道（刪掉舊頻道的面板）。"""
        old_channel = session.text_channel
        old_id = session.panel_message_id
        session.text_channel = channel
        if old_id is not None and old_channel is not None and getattr(old_channel, "id", None) != getattr(channel, "id", None):
            session.panel_message_id = None
            self._spawn(self._delete_message_by_id(old_channel, old_id))
        session.panel_repost = True

    # ========== 自動完成 ==========

    async def search_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        """搜尋歌曲的自動完成；有快取與逾時，避免超過 Discord 的 3 秒限制。"""
        query = str(current or "").strip()
        if len(query) < 2 or self._is_direct_query(query):
            return []
        key = query.casefold()
        now = time.monotonic()
        cached = self._autocomplete_cache.get(key)
        if cached is not None and now - cached[0] < AUTOCOMPLETE_CACHE_TTL:
            self._autocomplete_cache.move_to_end(key)
            return cached[1]
        player = getattr(interaction.guild, "voice_client", None)
        try:
            results, _node = await asyncio.wait_for(
                self._load_tracks(f"ytsearch:{query}", preferred=getattr(player, "node", None)),
                timeout=AUTOCOMPLETE_TIMEOUT,
            )
        except Exception:
            return []
        tracks, _ = self._unpack_results(results, all_results=True)
        choices: list[app_commands.Choice[str]] = []
        for track in tracks:
            uri = getattr(track, "uri", None)
            # 選項值上限 100 字，太長的網址放不進去
            if not isinstance(uri, str) or not uri or len(uri) > 100:
                continue
            title = _plain_title(track, 100)
            author = str(getattr(track, "author", "") or "").replace("\n", " ").strip()
            label = f"{title} - {author}" if author else title
            choices.append(app_commands.Choice(name=_truncate(label, 100), value=uri))
            if len(choices) >= 25:
                break
        self._autocomplete_cache[key] = (now, choices)
        self._autocomplete_cache.move_to_end(key)
        while len(self._autocomplete_cache) > AUTOCOMPLETE_CACHE_SIZE:
            self._autocomplete_cache.popitem(last=False)
        return choices

    async def queue_position_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[int]]:
        """列出隊列歌曲（位置 + 標題）供選擇。"""
        session = get_session(getattr(interaction.guild, "id", 0))
        if session is None or session.closing:
            return []
        needle = str(current or "").strip().casefold()
        choices: list[app_commands.Choice[int]] = []
        for index, track in enumerate(session.queue):
            label = f"{index + 1}. {_plain_title(track, 90)}"
            if needle and needle not in label.casefold():
                continue
            choices.append(app_commands.Choice(name=_truncate(label, 100), value=index + 1))
            if len(choices) >= 25:
                break
        return choices

    # ========== 斜線指令 ==========

    @app_commands.command(name=app_commands.locale_str("play", i18n_key="cmd.music.music.play.name"), description=app_commands.locale_str("Play a track, playlist or URL", i18n_key="cmd.music.music.play.desc"))
    @app_commands.describe(query=app_commands.locale_str("Track name or URL (autocomplete supported)", i18n_key="cmd.music.music.play.param.query"))
    @app_commands.autocomplete(query=search_autocomplete)
    async def play(self, interaction: discord.Interaction, query: str):
        """播放音樂（網址、播放清單或關鍵字的第一個結果）。"""
        await self._run_slash(interaction, lambda ack: self.op_play(interaction.guild, interaction.user, interaction.channel, query, ack=ack))

    @app_commands.command(name=app_commands.locale_str("search", i18n_key="cmd.music.music.search.name"), description=app_commands.locale_str("Search and pick tracks to queue", i18n_key="cmd.music.music.search.desc"))
    @app_commands.describe(query=app_commands.locale_str("Search for a track (autocomplete supported)", i18n_key="cmd.music.music.search.param.query"))
    @app_commands.autocomplete(query=search_autocomplete)
    async def search(self, interaction: discord.Interaction, query: str):
        """搜尋並從結果中挑選要加入的歌曲。"""
        direct = self._is_direct_query(query)
        await self._run_slash(
            interaction,
            lambda ack: self.op_search(interaction.guild, interaction.user, interaction.channel, query, ack=ack),
            ephemeral_defer=not direct,
        )

    @app_commands.command(name=app_commands.locale_str("radio", i18n_key="cmd.music.music.radio.name"), description=app_commands.locale_str("Switch to radio mode", i18n_key="cmd.music.music.radio.desc"))
    @app_commands.describe(station=app_commands.locale_str("The station to play", i18n_key="cmd.music.music.radio.param.station"))
    @app_commands.choices(station=[
        app_commands.Choice(name=app_commands.locale_str("LISTEN.moe", i18n_key="cmd.music.music.radio.choice.listenmoe"), value="listenmoe"),
        app_commands.Choice(name=app_commands.locale_str("LISTEN.moe KPOP", i18n_key="cmd.music.music.radio.choice.listenmoe_kpop"), value="listenmoe-kpop"),
        app_commands.Choice(name=app_commands.locale_str("R/a/dio", i18n_key="cmd.music.music.radio.choice.r_a_dio"), value="r-a-dio"),
        app_commands.Choice(name=app_commands.locale_str("Gensokyo Radio", i18n_key="cmd.music.music.radio.choice.gensokyo"), value="gensokyo"),
        app_commands.Choice(name=app_commands.locale_str("Nightwave Plaza", i18n_key="cmd.music.music.radio.choice.nightwave_plaza"), value="nightwave-plaza"),
        app_commands.Choice(name=app_commands.locale_str("laut.fm Lofi", i18n_key="cmd.music.music.radio.choice.lautfm_lofi"), value="lautfm-lofi"),
        app_commands.Choice(name=app_commands.locale_str("Radio Paradise", i18n_key="cmd.music.music.radio.choice.radioparadise"), value="radioparadise"),
        app_commands.Choice(name=app_commands.locale_str("Radio Paradise Mellow", i18n_key="cmd.music.music.radio.choice.radioparadise_mellow"), value="radioparadise-mellow"),
    ])
    async def radio(self, interaction: discord.Interaction, station: str):
        """切換到電台模式。"""
        await self._run_slash(interaction, lambda ack: self.op_radio(interaction.guild, interaction.user, interaction.channel, station, ack=ack))

    @app_commands.command(name=app_commands.locale_str("pause", i18n_key="cmd.music.music.pause.name"), description=app_commands.locale_str("Pause playback", i18n_key="cmd.music.music.pause.desc"))
    async def pause(self, interaction: discord.Interaction):
        """暫停播放。"""
        await self._run_slash(interaction, lambda ack: self.op_pause(interaction.guild, interaction.user, True, ack=ack))

    @app_commands.command(name=app_commands.locale_str("resume", i18n_key="cmd.music.music.resume.name"), description=app_commands.locale_str("Resume playback", i18n_key="cmd.music.music.resume.desc"))
    async def resume(self, interaction: discord.Interaction):
        """繼續播放。"""
        await self._run_slash(interaction, lambda ack: self.op_pause(interaction.guild, interaction.user, False, ack=ack))

    @app_commands.command(name=app_commands.locale_str("stop", i18n_key="cmd.music.music.stop.name"), description=app_commands.locale_str("Stop playback and disconnect", i18n_key="cmd.music.music.stop.desc"))
    async def stop(self, interaction: discord.Interaction):
        """停止播放並離開語音頻道。"""
        await self._run_slash(interaction, lambda ack: self.op_stop(interaction.guild, interaction.user, ack=ack))

    @app_commands.command(name=app_commands.locale_str("skip", i18n_key="cmd.music.music.skip.name"), description=app_commands.locale_str("Skip the current track (or vote to skip)", i18n_key="cmd.music.music.skip.desc"))
    async def skip(self, interaction: discord.Interaction):
        """跳過目前的歌曲；不是擁有者時改為投票。"""
        await self._run_slash(interaction, lambda ack: self.op_skip(interaction.guild, interaction.user, ack=ack))

    @app_commands.command(name=app_commands.locale_str("previous", i18n_key="cmd.music.music.previous.name"), description=app_commands.locale_str("Play the previous track again", i18n_key="cmd.music.music.previous.desc"))
    async def previous(self, interaction: discord.Interaction):
        """重播上一首歌。"""
        await self._run_slash(interaction, lambda ack: self.op_previous(interaction.guild, interaction.user, ack=ack))

    @app_commands.command(name=app_commands.locale_str("queue", i18n_key="cmd.music.music.queue.name"), description=app_commands.locale_str("View and manage the playback queue", i18n_key="cmd.music.music.queue.desc"))
    async def queue(self, interaction: discord.Interaction):
        """查看與管理播放隊列（只有自己看得到）。"""
        await self._send_interaction(interaction, self._queue_reply(interaction.guild, interaction.user, private=True))

    @app_commands.command(name=app_commands.locale_str("now-playing", i18n_key="cmd.music.music.now_playing.name"), description=app_commands.locale_str("Bring the player panel to the bottom of this channel", i18n_key="cmd.music.music.now_playing.desc"))
    async def now_playing(self, interaction: discord.Interaction):
        """把播放面板移到這個頻道的最下方。"""
        await self._run_slash(
            interaction,
            lambda ack: self.op_now_playing(interaction.guild, interaction.user, interaction.channel, ack=ack),
            ephemeral_defer=True,
        )

    @app_commands.command(name=app_commands.locale_str("volume", i18n_key="cmd.music.music.volume.name"), description=app_commands.locale_str("Show or adjust the volume", i18n_key="cmd.music.music.volume.desc"))
    @app_commands.describe(level=app_commands.locale_str("Volume level (0-100); leave empty to show the current volume", i18n_key="cmd.music.music.volume.param.level"))
    async def volume(self, interaction: discord.Interaction, level: Optional[app_commands.Range[int, 0, 100]] = None):
        """查看或調整音量。"""
        await self._run_slash(interaction, lambda ack: self.op_volume(interaction.guild, interaction.user, level, ack=ack))

    @app_commands.command(name=app_commands.locale_str("loop", i18n_key="cmd.music.music.loop.name"), description=app_commands.locale_str("Set the loop mode", i18n_key="cmd.music.music.loop.desc"))
    @app_commands.describe(mode=app_commands.locale_str("Loop mode (leave empty to cycle)", i18n_key="cmd.music.music.loop.param.mode"))
    @app_commands.choices(mode=[
        app_commands.Choice(name=app_commands.locale_str("Loop off", i18n_key="cmd.music.music.loop.choice.0"), value=0),
        app_commands.Choice(name=app_commands.locale_str("Loop track", i18n_key="cmd.music.music.loop.choice.1"), value=1),
        app_commands.Choice(name=app_commands.locale_str("Loop queue", i18n_key="cmd.music.music.loop.choice.2"), value=2),
    ])
    async def loop(self, interaction: discord.Interaction, mode: Optional[int] = None):
        """設定循環模式；不指定時依序切換。"""
        loop_mode = LoopMode(mode) if mode is not None else None
        await self._run_slash(interaction, lambda ack: self.op_loop(interaction.guild, interaction.user, loop_mode, ack=ack))

    @app_commands.command(name=app_commands.locale_str("shuffle", i18n_key="cmd.music.music.shuffle.name"), description=app_commands.locale_str("Shuffle the queue", i18n_key="cmd.music.music.shuffle.desc"))
    async def shuffle(self, interaction: discord.Interaction):
        """隨機打亂隊列。"""
        await self._run_slash(interaction, lambda ack: self.op_shuffle(interaction.guild, interaction.user, ack=ack))

    @app_commands.command(name=app_commands.locale_str("recommend", i18n_key="cmd.music.music.recommend.name"), description=app_commands.locale_str("Queue tracks similar to the current one", i18n_key="cmd.music.music.recommend.desc"))
    @app_commands.describe(count=app_commands.locale_str("How many recommendations to add (1-10, default 5)", i18n_key="cmd.music.music.recommend.param.count"))
    async def recommend(self, interaction: discord.Interaction, count: Optional[app_commands.Range[int, 1, 10]] = 5):
        """依目前的歌曲推薦相似歌曲並加入隊列。"""
        await self._run_slash(interaction, lambda ack: self.op_recommend(interaction.guild, interaction.user, count or 5, ack=ack))

    @app_commands.command(name=app_commands.locale_str("remove", i18n_key="cmd.music.music.remove.name"), description=app_commands.locale_str("Remove a track from the queue", i18n_key="cmd.music.music.remove.desc"))
    @app_commands.describe(position=app_commands.locale_str("Queue position (autocomplete supported)", i18n_key="cmd.music.music.remove.param.position"))
    @app_commands.autocomplete(position=queue_position_autocomplete)
    async def remove(self, interaction: discord.Interaction, position: int):
        """從隊列移除歌曲（點歌者本人或擁有者可移除）。"""
        await self._run_slash(interaction, lambda ack: self.op_remove(interaction.guild, interaction.user, position=position, ack=ack))

    @app_commands.command(name=app_commands.locale_str("move", i18n_key="cmd.music.music.move.name"), description=app_commands.locale_str("Move a track to another position in the queue", i18n_key="cmd.music.music.move.desc"))
    @app_commands.describe(
        position=app_commands.locale_str("Track to move (autocomplete supported)", i18n_key="cmd.music.music.move.param.position"),
        new_position=app_commands.locale_str("New position (1 = play next)", i18n_key="cmd.music.music.move.param.new_position"),
    )
    @app_commands.autocomplete(position=queue_position_autocomplete)
    async def move(self, interaction: discord.Interaction, position: int, new_position: int = 1):
        """調整隊列中歌曲的位置。"""
        await self._run_slash(interaction, lambda ack: self.op_move(interaction.guild, interaction.user, position=position, target=new_position, ack=ack))

    @app_commands.command(name=app_commands.locale_str("skip-to", i18n_key="cmd.music.music.skip_to.name"), description=app_commands.locale_str("Jump straight to a track in the queue", i18n_key="cmd.music.music.skip_to.desc"))
    @app_commands.describe(position=app_commands.locale_str("Queue position (autocomplete supported)", i18n_key="cmd.music.music.skip_to.param.position"))
    @app_commands.autocomplete(position=queue_position_autocomplete)
    async def skip_to(self, interaction: discord.Interaction, position: int):
        """直接跳到隊列中的某首歌。"""
        await self._run_slash(interaction, lambda ack: self.op_jump(interaction.guild, interaction.user, position=position, ack=ack))

    @app_commands.command(name=app_commands.locale_str("clear", i18n_key="cmd.music.music.clear.name"), description=app_commands.locale_str("Clear the queue", i18n_key="cmd.music.music.clear.desc"))
    async def clear(self, interaction: discord.Interaction):
        """清空隊列（目前的歌會繼續播）。"""
        await self._run_slash(interaction, lambda ack: self.op_clear(interaction.guild, interaction.user, ack=ack))

    @app_commands.command(name=app_commands.locale_str("seek", i18n_key="cmd.music.music.seek.name"), description=app_commands.locale_str("Jump to a time in the current track", i18n_key="cmd.music.music.seek.desc"))
    @app_commands.describe(position=app_commands.locale_str("Time such as 1:30 or 90, or +15 / -10 to move relatively", i18n_key="cmd.music.music.seek.param.position"))
    async def seek(self, interaction: discord.Interaction, position: str):
        """跳到目前歌曲的指定時間。"""
        await self._run_slash(interaction, lambda ack: self.op_seek(interaction.guild, interaction.user, position, ack=ack))

    @app_commands.command(name=app_commands.locale_str("autoplay", i18n_key="cmd.music.music.autoplay.name"), description=app_commands.locale_str("Keep playing similar tracks when the queue runs out", i18n_key="cmd.music.music.autoplay.desc"))
    @app_commands.describe(enabled=app_commands.locale_str("On or off (leave empty to toggle)", i18n_key="cmd.music.music.autoplay.param.enabled"))
    async def autoplay(self, interaction: discord.Interaction, enabled: Optional[bool] = None):
        """切換自動播放。"""
        await self._run_slash(interaction, lambda ack: self.op_autoplay(interaction.guild, interaction.user, enabled, ack=ack))

    @app_commands.command(name=app_commands.locale_str("filter", i18n_key="cmd.music.music.filter.name"), description=app_commands.locale_str("Apply an audio effect", i18n_key="cmd.music.music.filter.desc"))
    @app_commands.describe(preset=app_commands.locale_str("Effect preset", i18n_key="cmd.music.music.filter.param.preset"))
    @app_commands.choices(preset=[
        app_commands.Choice(name=app_commands.locale_str("Off", i18n_key="cmd.music.music.filter.choice.off"), value="off"),
        app_commands.Choice(name=app_commands.locale_str("Bass boost", i18n_key="cmd.music.music.filter.choice.bassboost"), value="bassboost"),
        app_commands.Choice(name=app_commands.locale_str("Nightcore", i18n_key="cmd.music.music.filter.choice.nightcore"), value="nightcore"),
        app_commands.Choice(name=app_commands.locale_str("Vaporwave", i18n_key="cmd.music.music.filter.choice.vaporwave"), value="vaporwave"),
        app_commands.Choice(name=app_commands.locale_str("8D audio", i18n_key="cmd.music.music.filter.choice.8d"), value="8d"),
        app_commands.Choice(name=app_commands.locale_str("Karaoke", i18n_key="cmd.music.music.filter.choice.karaoke"), value="karaoke"),
        app_commands.Choice(name=app_commands.locale_str("Soft", i18n_key="cmd.music.music.filter.choice.soft"), value="soft"),
    ])
    async def filter_command(self, interaction: discord.Interaction, preset: str):
        """套用音效預設。"""
        await self._run_slash(interaction, lambda ack: self.op_filter(interaction.guild, interaction.user, preset, ack=ack))

    @app_commands.command(name=app_commands.locale_str("lyrics", i18n_key="cmd.music.music.lyrics.name"), description=app_commands.locale_str("Show lyrics for the current track or a search", i18n_key="cmd.music.music.lyrics.desc"))
    @app_commands.describe(query=app_commands.locale_str("Song to look up (leave empty for the current track)", i18n_key="cmd.music.music.lyrics.param.query"))
    async def lyrics(self, interaction: discord.Interaction, query: Optional[str] = None):
        """查詢歌詞（只有自己看得到）。"""
        await self._run_slash(
            interaction,
            lambda ack: self.op_lyrics(interaction.guild, interaction.user, query, ack=ack),
            ephemeral_defer=True,
        )

    @app_commands.command(name=app_commands.locale_str("nodes", i18n_key="cmd.music.music.nodes.name"), description=app_commands.locale_str("View Lavalink node status", i18n_key="cmd.music.music.nodes.desc"))
    async def nodes_command(self, interaction: discord.Interaction):
        """查看 Lavalink 節點狀態。"""
        await self._run_slash(interaction, lambda ack: self.op_nodes(interaction.guild, ack=ack), ephemeral_defer=True)

    @session_group.command(name=app_commands.locale_str("info", i18n_key="cmd.music.music.session.info.name"), description=app_commands.locale_str("Show the session owner, settings and permissions", i18n_key="cmd.music.music.session.info.desc"))
    async def session_info(self, interaction: discord.Interaction):
        """顯示工作階段資訊。"""
        await self._send_interaction(interaction, self._session_info_reply(interaction.guild))

    @session_group.command(name=app_commands.locale_str("claim", i18n_key="cmd.music.music.session.claim.name"), description=app_commands.locale_str("Become the session owner when the owner is away", i18n_key="cmd.music.music.session.claim.desc"))
    async def session_claim(self, interaction: discord.Interaction):
        """擁有者不在時接手工作階段。"""
        await self._run_slash(interaction, lambda ack: self.op_claim(interaction.guild, interaction.user, ack=ack))

    @session_group.command(name=app_commands.locale_str("transfer", i18n_key="cmd.music.music.session.transfer.name"), description=app_commands.locale_str("Hand the session over to another listener", i18n_key="cmd.music.music.session.transfer.desc"))
    @app_commands.describe(member=app_commands.locale_str("The new owner (must be in the voice channel)", i18n_key="cmd.music.music.session.transfer.param.member"))
    async def session_transfer(self, interaction: discord.Interaction, member: discord.Member):
        """把擁有者轉交給頻道裡的其他人。"""
        await self._run_slash(interaction, lambda ack: self.op_transfer(interaction.guild, interaction.user, member, ack=ack))

    @session_group.command(name=app_commands.locale_str("lock", i18n_key="cmd.music.music.session.lock.name"), description=app_commands.locale_str("Only let the owner and admins add tracks", i18n_key="cmd.music.music.session.lock.desc"))
    @app_commands.describe(enabled=app_commands.locale_str("On or off (leave empty to toggle)", i18n_key="cmd.music.music.session.lock.param.enabled"))
    async def session_lock(self, interaction: discord.Interaction, enabled: Optional[bool] = None):
        """鎖定點歌：只有擁有者與管理員能加歌。"""
        await self._run_slash(interaction, lambda ack: self.op_lock(interaction.guild, interaction.user, enabled, ack=ack))

    @app_commands.command(name=app_commands.locale_str("restore-queue", i18n_key="cmd.music.music.restore_queue.name"), description=app_commands.locale_str("Restore the playback state saved before restart", i18n_key="cmd.music.music.restore_queue.desc"))
    async def restore_queue(self, interaction: discord.Interaction):
        """回復重啟前儲存的完整播放狀態，並相容舊版 URI 隊列。"""
        await interaction.response.defer()

        if not await self._ensure_not_radio_mode(interaction, interaction.guild.id):
            return

        saved = get_server_config(interaction.guild.id, MUSIC_SAVED_STATE_KEY)
        if not isinstance(saved, dict):
            await interaction.followup.send(t("music.err.no_saved_state"), ephemeral=True)
            return

        current_format = saved.get("version") == MUSIC_SAVED_STATE_VERSION
        mode = saved.get("mode", "track") if current_format else "track"
        if mode not in ("track", "radio"):
            await interaction.followup.send(t("music.err.unsupported_saved_mode", mode=mode), ephemeral=True)
            return
        current_descriptor, queue_descriptors = self._saved_track_descriptors(saved)
        if mode == "track" and not current_descriptor and not queue_descriptors:
            await interaction.followup.send(t("music.err.no_saved_state"), ephemeral=True)
            return
        if mode == "radio" and saved.get("radio_station") not in RADIO_STATIONS:
            await interaction.followup.send(t("music.err.saved_radio_gone"), ephemeral=True)
            return

        member = interaction.user
        voice_channel = getattr(getattr(member, "voice", None), "channel", None)
        if voice_channel is None:
            await interaction.followup.send(t("music.err.join_voice"), ephemeral=True)
            return

        guild = interaction.guild
        permission_error = self._voice_restore_error(guild, voice_channel)
        if permission_error:
            await interaction.followup.send(t("music.err.voice_restore_failed", reason=permission_error), ephemeral=True)
            return

        player: Optional[lava_lyra.Player] = guild.voice_client
        if player and voice_channel.id != player.channel.id:
            await interaction.followup.send(t("music.err.same_voice_channel"), ephemeral=True)
            return
        if mode == "radio" and player and (player.is_playing or player.current):
            await interaction.followup.send(t("music.err.stop_before_restore_radio"), ephemeral=True)
            return
        session = get_session(guild.id)
        if player is not None and session is not None and not session.closing:
            actor = self._resolve_actor(guild, member, session, player)
            if (session.locked or mode == "radio") and not actor.is_dj:
                await interaction.followup.send(self._dj_error(session).content, ephemeral=True)
                return

        guild_id = guild.id
        loaded_entries: list[tuple[dict[str, Any], lava_lyra.Track, bool]] = []
        restore_node = None
        failed = 0
        if mode == "track":
            try:
                restore_node = None if player else lava_lyra.NodePool.get_node()
                source = player or restore_node
            except Exception as e:
                await interaction.followup.send(t("music.err.no_lavalink_node", error=str(e)), ephemeral=True)
                return
            descriptors = []
            if current_descriptor:
                descriptors.append((current_descriptor, True))
            descriptors.extend((descriptor, False) for descriptor in queue_descriptors)

            for descriptor, is_current in descriptors:
                try:
                    track = await self._load_saved_track(source, descriptor, prefer_uri=True)
                except Exception as e:
                    identifier = descriptor.get("uri") or "encoded track"
                    log(f"Failed to load saved track {identifier}: {e}", level=logging.WARNING, module_name="Music", guild=guild)
                    failed += 1
                    continue
                if isinstance(descriptor.get("requester_id"), int):
                    self._restore_requester(guild, track, descriptor)
                else:
                    _set_requester(track, member)
                loaded_entries.append((descriptor, track, is_current))

            if not loaded_entries:
                await interaction.followup.send(t("music.err.all_saved_tracks_failed", count=failed, failed=failed), ephemeral=True)
                return

        added = len(loaded_entries)
        dropped = 0
        needs_start_confirmation = False
        created_player = False
        joined = False
        own_pending: Optional[PendingRestore] = None

        try:
            async with self._lock_for(guild_id):
                # 載入歌曲可能要好幾秒，這段期間有人點歌或機器人被移走都有可能：進鎖後重新確認
                player = guild.voice_client
                if player is None:
                    player_cls = partial(lava_lyra.Player, node=restore_node) if restore_node else lava_lyra.Player
                    try:
                        player = await voice_channel.connect(cls=player_cls, self_deaf=True)
                    except Exception as e:
                        await interaction.followup.send(t("music.err.connect_failed", error=str(e)), ephemeral=True)
                        return
                    created_player = True
                    if isinstance(voice_channel, discord.StageChannel):
                        try:
                            await guild.me.edit(suppress=False)
                        except Exception:
                            pass
                elif getattr(getattr(player, "channel", None), "id", None) != voice_channel.id:
                    await interaction.followup.send(t("music.err.same_voice_channel"), ephemeral=True)
                    return

                session = get_session(guild_id)
                joined = not created_player and session is not None and not session.closing
                if joined:
                    # 已有進行中的工作階段：只把保存的歌加進隊列，音量、循環、音效沿用目前的設定，
                    # 也不掛還原確認（還原失敗的清理會拆掉整個工作階段）
                    actor = self._resolve_actor(guild, member, session, player)
                    if (session.locked or mode == "radio") and not actor.is_dj:
                        await interaction.followup.send(self._dj_error(session).content, ephemeral=True)
                        return
                    if session.radio_station:
                        await interaction.followup.send(self._radio_error(session).content, ephemeral=True)
                        return
                    if mode == "radio" and getattr(player, "current", None) is not None:
                        await interaction.followup.send(t("music.err.stop_before_restore_radio"), ephemeral=True)
                        return
                else:
                    session = self._create_session(
                        guild,
                        owner=member,
                        text_channel=self._panel_channel_for(guild, interaction.channel, voice_channel),
                    )
                    if current_format:
                        self._apply_saved_settings(session, saved, voice_channel, keep_owner=True)
                        await player.set_volume(max(0, min(100, int(saved.get("volume", 100)))))
                        if mode == "track":
                            try:
                                session.loop_mode = LoopMode(int(saved.get("loop_mode", LoopMode.OFF.value)))
                            except (TypeError, ValueError):
                                session.loop_mode = LoopMode.OFF

                if mode == "radio":
                    station = RADIO_STATIONS[saved["radio_station"]]
                    if joined:
                        await self._activate_radio_mode(guild, session.text_channel, player, station)
                    else:
                        own_pending = self._arm_restore_confirmation(guild, player, None, interaction.channel)
                        await self._activate_radio_mode(guild, session.text_channel, player, station)
                        self._start_restore_confirmation_timeout(guild, own_pending)
                        needs_start_confirmation = True
                        if saved.get("paused"):
                            await player.set_pause(True)
                    added = 1
                elif joined:
                    room = MAX_QUEUE_SIZE - len(session.queue)
                    if room <= 0:
                        await interaction.followup.send(t("music.err.queue_full", limit=MAX_QUEUE_SIZE), ephemeral=True)
                        return
                    accepted = [track for _, track, _ in loaded_entries[:room]]
                    dropped = len(loaded_entries) - len(accepted)
                    added = len(accepted)
                    session.queue.extend(accepted)
                    if getattr(player, "current", None) is None:
                        session.consecutive_failures = 0
                        session.halted = False
                        await self._play_next(guild, player, session)
                else:
                    queue = session.queue
                    if player.is_playing or player.current:
                        queue.extend(track for _, track, _ in loaded_entries)
                    else:
                        descriptor, track_to_play, is_saved_current = loaded_entries.pop(0)
                        start_position = 0
                        if is_saved_current:
                            saved_position = max(0, int(descriptor.get("position_ms", 0) or 0))
                            length = int(getattr(track_to_play, "length", 0) or 0)
                            if length > 0 and saved_position >= length:
                                added -= 1
                                if loaded_entries:
                                    descriptor, track_to_play, is_saved_current = loaded_entries.pop(0)
                                else:
                                    if not set_server_config(guild_id, MUSIC_SAVED_STATE_KEY, None):
                                        raise RuntimeError(t("music.err.clear_played_state_failed"))
                                    if created_player:
                                        await self._discard_restore_player(guild_id, player)
                                    await interaction.followup.send(t("music.msg.restore_played_out"))
                                    return
                            elif getattr(track_to_play, "is_seekable", False):
                                start_position = saved_position

                        own_pending = self._arm_restore_confirmation(guild, player, track_to_play, interaction.channel)
                        await player.play(track_to_play, start=start_position)
                        session.track_started_at = time.time()
                        self._presence_anchor(guild_id, track_to_play, start_position)
                        session.halted = False
                        self._leave_idle(session)
                        self._start_restore_confirmation_timeout(guild, own_pending)
                        needs_start_confirmation = True
                        queue.extend(track for _, track, _ in loaded_entries)
                        if saved.get("paused"):
                            await player.set_pause(True)

                if not needs_start_confirmation and not set_server_config(guild_id, MUSIC_SAVED_STATE_KEY, None):
                    raise RuntimeError(t("music.err.clear_restored_state_failed"))
                if not joined:
                    if session.filter_preset != "off":
                        try:
                            await self._apply_filter_preset(player, session.filter_preset)
                        except Exception as e:
                            log(f"Failed to re-apply the saved filter: {e}", level=logging.WARNING, module_name="Music", guild=guild)
                            session.filter_preset = "off"
                    self._start_empty_channel_timer(guild, player)
                self._schedule_panel(guild_id, repost=True)
        except Exception as e:
            if own_pending is not None and self._pending_restores.get(guild_id) is own_pending:
                self._cancel_pending_restore(guild_id)
            if created_player:
                await self._discard_restore_player(guild_id, player)
            log(f"Manual playback-state restore failed: {e}", level=logging.ERROR, module_name="Music", guild=guild)
            await interaction.followup.send(t("music.err.restore_manual_failed", error=str(e)))
            return

        if mode == "radio":
            msg = t("music.msg.restore_radio_done", station=RADIO_STATIONS[saved["radio_station"]].display_name)
        else:
            msg = t("music.msg.restore_tracks_done", count=added)
        if failed:
            msg += t("music.msg.restore_failed_count_suffix", count=failed, failed=failed)
        if dropped:
            msg += "\n" + t("music.added.dropped", count=dropped, limit=MAX_QUEUE_SIZE)
        await interaction.followup.send(msg)

    # ========== 文字指令 ==========

    async def _run_ctx(self, ctx: commands.Context, op) -> None:
        async def ack():
            try:
                await ctx.typing()
            except Exception:
                pass

        reply = await self._safe(op(ack))
        if reply.ok and reply.code == "panel":
            return  # 面板本身就是回覆
        await self._send_ctx(ctx, reply)

    @commands.command(name="play", aliases=["p", "播放"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_play(self, ctx: commands.Context, *, query: Optional[str] = None):
        """播放音樂；沒有參數時繼續播放。"""
        if query is None:
            await self._run_ctx(ctx, lambda ack: self.op_pause(ctx.guild, ctx.author, False, ack=ack))
            return
        await self._run_ctx(ctx, lambda ack: self.op_play(ctx.guild, ctx.author, ctx.channel, query, ack=ack))

    @commands.command(name="radio", aliases=["station", "電台"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_radio(self, ctx: commands.Context, station: str):
        """切換到電台模式。"""
        key = resolve_station_key(station)
        if key is None:
            available = ", ".join(f"`{station_key}`" for station_key in RADIO_STATIONS)
            await ctx.send(t("music.err.available_radio_stations", stations=available), allowed_mentions=NO_PINGS)
            return
        await self._run_ctx(ctx, lambda ack: self.op_radio(ctx.guild, ctx.author, ctx.channel, key, ack=ack))

    @commands.command(name="pause", aliases=["暫停"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_pause(self, ctx: commands.Context):
        """暫停播放。"""
        await self._run_ctx(ctx, lambda ack: self.op_pause(ctx.guild, ctx.author, True, ack=ack))

    @commands.command(name="resume", aliases=["繼續"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_resume(self, ctx: commands.Context):
        """繼續播放。"""
        await self._run_ctx(ctx, lambda ack: self.op_pause(ctx.guild, ctx.author, False, ack=ack))

    @commands.command(name="stop", aliases=["停止", "leave", "離開"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_stop(self, ctx: commands.Context):
        """停止播放並離開語音頻道。"""
        await self._run_ctx(ctx, lambda ack: self.op_stop(ctx.guild, ctx.author, ack=ack))

    @commands.command(name="skip", aliases=["sk", "跳過", "下一首"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_skip(self, ctx: commands.Context):
        """跳過目前的歌曲（或投票跳過）。"""
        await self._run_ctx(ctx, lambda ack: self.op_skip(ctx.guild, ctx.author, ack=ack))

    @commands.command(name="previous", aliases=["prev", "back", "上一首"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_previous(self, ctx: commands.Context):
        """重播上一首歌。"""
        await self._run_ctx(ctx, lambda ack: self.op_previous(ctx.guild, ctx.author, ack=ack))

    @commands.command(name="queue", aliases=["qu", "隊列"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_queue(self, ctx: commands.Context):
        """查看播放隊列。"""
        await self._send_ctx(ctx, self._queue_reply(ctx.guild, ctx.author, private=False))

    @commands.command(name="nowplaying", aliases=["np", "現正播放"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_now_playing(self, ctx: commands.Context):
        """把播放面板移到最下方。"""
        await self._run_ctx(ctx, lambda ack: self.op_now_playing(ctx.guild, ctx.author, ctx.channel, ack=ack))

    @commands.command(name="loop", aliases=["lp", "循環"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_loop(self, ctx: commands.Context, mode: Optional[str] = None):
        """設定循環模式（off / track / queue），不指定時依序切換。"""
        # i18n: skip-start (input syntax)
        mode_map = {
            "off": LoopMode.OFF, "關閉": LoopMode.OFF, "0": LoopMode.OFF,
            "track": LoopMode.TRACK, "single": LoopMode.TRACK, "單曲": LoopMode.TRACK, "1": LoopMode.TRACK,
            "queue": LoopMode.QUEUE, "all": LoopMode.QUEUE, "隊列": LoopMode.QUEUE, "全部": LoopMode.QUEUE, "2": LoopMode.QUEUE,
        }
        # i18n: skip-end
        new_mode = None
        if mode is not None:
            new_mode = mode_map.get(mode.strip().casefold())
            if new_mode is None:
                await ctx.send(t("music.err.invalid_loop_mode"), allowed_mentions=NO_PINGS)
                return
        await self._run_ctx(ctx, lambda ack: self.op_loop(ctx.guild, ctx.author, new_mode, ack=ack))

    @commands.command(name="volume", aliases=["vol", "音量"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_volume(self, ctx: commands.Context, level: Optional[str] = None):
        """查看或調整音量；支援 +10 / -10 相對調整。"""
        raw = (level or "").strip()
        if not raw:
            await self._run_ctx(ctx, lambda ack: self.op_volume(ctx.guild, ctx.author, ack=ack))
        elif raw[0] in "+-" and raw[1:].isdigit():
            await self._run_ctx(ctx, lambda ack: self.op_volume(ctx.guild, ctx.author, delta=int(raw), ack=ack))
        elif raw.isdigit():
            await self._run_ctx(ctx, lambda ack: self.op_volume(ctx.guild, ctx.author, int(raw), ack=ack))
        else:
            await ctx.send(t("music.err.volume_range"), allowed_mentions=NO_PINGS)

    @commands.command(name="shuffle", aliases=["sh", "隨機"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_shuffle(self, ctx: commands.Context):
        """隨機打亂隊列。"""
        await self._run_ctx(ctx, lambda ack: self.op_shuffle(ctx.guild, ctx.author, ack=ack))

    @commands.command(name="recommend", aliases=["rec", "推薦"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_recommend(self, ctx: commands.Context, count: int = 5):
        """依目前的歌曲推薦相似歌曲。"""
        await self._run_ctx(ctx, lambda ack: self.op_recommend(ctx.guild, ctx.author, count, ack=ack))

    @commands.command(name="remove", aliases=["rm", "移除"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_remove(self, ctx: commands.Context, position: int):
        """從隊列移除指定位置的歌曲。"""
        await self._run_ctx(ctx, lambda ack: self.op_remove(ctx.guild, ctx.author, position=position, ack=ack))

    @commands.command(name="move", aliases=["mv", "移動"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_move(self, ctx: commands.Context, position: int, new_position: int = 1):
        """把隊列中的歌移到新位置（預設移到下一首）。"""
        await self._run_ctx(ctx, lambda ack: self.op_move(ctx.guild, ctx.author, position=position, target=new_position, ack=ack))

    @commands.command(name="skipto", aliases=["jump", "跳到"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_skip_to(self, ctx: commands.Context, position: int):
        """直接跳到隊列中的某首歌。"""
        await self._run_ctx(ctx, lambda ack: self.op_jump(ctx.guild, ctx.author, position=position, ack=ack))

    @commands.command(name="clearqueue", aliases=["cq", "清空隊列"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_clear_queue(self, ctx: commands.Context):
        """清空隊列。"""
        await self._run_ctx(ctx, lambda ack: self.op_clear(ctx.guild, ctx.author, ack=ack))

    @commands.command(name="seek", aliases=["快轉"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_seek(self, ctx: commands.Context, *, position: str):
        """跳到指定時間（1:30、90、+15、-10）。"""
        await self._run_ctx(ctx, lambda ack: self.op_seek(ctx.guild, ctx.author, position, ack=ack))

    @commands.command(name="autoplay", aliases=["ap", "自動播放"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_autoplay(self, ctx: commands.Context, enabled: Optional[bool] = None):
        """切換自動播放。"""
        await self._run_ctx(ctx, lambda ack: self.op_autoplay(ctx.guild, ctx.author, enabled, ack=ack))

    @commands.command(name="filter", aliases=["fx", "音效"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_filter(self, ctx: commands.Context, preset: Optional[str] = None):
        """套用音效；不指定時開啟選單。"""
        if preset is None:
            await self._send_ctx(ctx, self._panel_dialog(ctx.guild, ctx.author, "filter"))
            return
        preset_aliases = {
            "none": "off",
            "reset": "off",
            "bass": "bassboost",
            "nc": "nightcore",
            "vapor": "vaporwave",
            "vw": "vaporwave",
            "lowpass": "soft",
        }
        key = preset.strip().casefold()
        key = preset_aliases.get(key, key)
        await self._run_ctx(ctx, lambda ack: self.op_filter(ctx.guild, ctx.author, key, ack=ack))

    @commands.command(name="lyrics", aliases=["ly", "歌詞"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_lyrics(self, ctx: commands.Context, *, query: Optional[str] = None):
        """查詢歌詞。"""
        await self._run_ctx(ctx, lambda ack: self.op_lyrics(ctx.guild, ctx.author, query, ack=ack))

    @commands.command(name="claim", aliases=["認領"])  # i18n: skip (input syntax)
    @commands.guild_only()
    async def text_claim(self, ctx: commands.Context):
        """擁有者不在時接手音樂工作階段。"""
        await self._run_ctx(ctx, lambda ack: self.op_claim(ctx.guild, ctx.author, ack=ack))


@app_commands.allowed_installs(guilds=True, users=False)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=False)
class MusicPresenceCommands(commands.GroupCog,
                            group_name=app_commands.locale_str("music-presence", i18n_key="cmd.music.music_presence.root.name"),
                            group_description=app_commands.locale_str("Show the music you listen to on your Discord profile (experimental)", i18n_key="cmd.music.music_presence.root.desc")):
    """音樂 Rich Presence 的個人設定（授權是每位使用者全域一份，所以私訊 Bot 也能用）。

    /music 已經有 24 個指令加上 session 群組，達到 Discord 每個群組 25 個子項的上限，
    再加子群組會讓整組指令無法同步，所以獨立成 /music-presence。
    """

    def __init__(self, bot):
        super().__init__()
        self.bot = bot

    @app_commands.command(name=app_commands.locale_str("link", i18n_key="cmd.music.music_presence.link.name"), description=app_commands.locale_str("Learn what Rich Presence does and link it", i18n_key="cmd.music.music_presence.link.desc"))
    async def link(self, interaction: discord.Interaction):
        """說明並開始連結（也是首次介紹被關掉後的入口）。"""
        await music_presence.open_consent(interaction)

    @app_commands.command(name=app_commands.locale_str("status", i18n_key="cmd.music.music_presence.status.name"), description=app_commands.locale_str("Show your Rich Presence link status", i18n_key="cmd.music.music_presence.status.desc"))
    async def status(self, interaction: discord.Interaction):
        """查看連結狀態與目前顯示的內容。"""
        await music_presence.show_status(interaction)

    @app_commands.command(name=app_commands.locale_str("disconnect", i18n_key="cmd.music.music_presence.disconnect.name"), description=app_commands.locale_str("Unlink Rich Presence and delete the stored authorization", i18n_key="cmd.music.music_presence.disconnect.desc"))
    async def disconnect(self, interaction: discord.Interaction):
        """清除目前的活動並刪除保存的授權。"""
        await music_presence.run_disconnect(interaction)

    @app_commands.command(name=app_commands.locale_str("enable", i18n_key="cmd.music.music_presence.enable.name"), description=app_commands.locale_str("Show what you listen to again", i18n_key="cmd.music.music_presence.enable.desc"))
    async def enable(self, interaction: discord.Interaction):
        """重新開啟顯示。"""
        await music_presence.run_set_enabled(interaction, True)

    @app_commands.command(name=app_commands.locale_str("disable", i18n_key="cmd.music.music_presence.disable.name"), description=app_commands.locale_str("Stop showing what you listen to (keeps the link)", i18n_key="cmd.music.music_presence.disable.desc"))
    async def disable(self, interaction: discord.Interaction):
        """暫停顯示，保留連結。"""
        await music_presence.run_set_enabled(interaction, False)


# 公開提示與重新連結通知上的按鈕在重啟後仍然可以按
bot.add_dynamic_items(music_presence.PresenceLinkButton)
asyncio.run(bot.add_cog(Music(bot)))
asyncio.run(bot.add_cog(MusicPresenceCommands(bot)))
