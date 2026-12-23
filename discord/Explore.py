from globalenv import bot, start_bot, set_server_config, get_server_config, get_all_server_config_key, set_user_data, get_user_data, config, modules, on_ready_tasks
import hashlib
import json
import discord
from discord.ext import commands
from discord import app_commands
from database import db
from flask import jsonify, render_template, request, send_from_directory, abort, g, redirect
import datetime
import time
import asyncio
import sqlite3
from weakref import WeakValueDictionary
import os
import subprocess
import base64
from Activity import ActivityEntry
import requests
import secrets
import uuid as _uuid_mod
import io
from PIL import Image
from functools import wraps
import threading
import urllib.parse
from logger import log
import logging
import re
import math
import random
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from economy_integrity import read_user_value, write_user_value
from casino_service import CasinoError, default_casino_service, init_casino_tables
import atexit
import explore_metrics
import i18n
from i18n import t

import socketio as socketio_asgi

from asgiref.sync import SyncToAsync
from asgiref.wsgi import WsgiToAsgi, WsgiToAsgiInstance

if "Website" in modules:
    from Website import app
else:
    raise Exception("Website module not found")


EXPLORE_GAME_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Explore")
EXPLORE_IMMUTABLE_MAX_AGE = 60 * 60 * 24 * 365


def _resolve_explore_build_id() -> str:
    """Use the deployed Explore submodule commit as its static asset version."""
    try:
        result = subprocess.run(
            ["git", "-C", EXPLORE_GAME_DIR, "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        commit = result.stdout.strip().lower()
        if re.fullmatch(r"[0-9a-f]{40}", commit):
            return commit
        raise ValueError(f"unexpected commit value: {commit!r}")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        fallback = f"runtime-{_uuid_mod.uuid4().hex}"
        log(
            f"Unable to resolve Explore submodule commit; using {fallback}: {exc}",
            level=logging.WARNING,
            module_name="Explore",
        )
        return fallback


EXPLORE_BUILD_ID = _resolve_explore_build_id()

def init_db():
    with db.get_connection() as conn:
        cursor = conn.cursor()

        # Create explore_space_tiles table
        # Stores space map as sparse tiles: (x, y, z) -> tile_id
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS explore_space_tiles (
                guild_id INTEGER NOT NULL,
                x INTEGER NOT NULL,
                y INTEGER NOT NULL,
                z INTEGER NOT NULL,
                tile_id TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (guild_id, x, y, z)
            )
        ''')
        # 空間裡擺放的家具。space_key 目前是 guild:<id>，之後的個人房間可以用 user:<id>。
        # 圖塊表（explore_space_tiles）不動，是房間的底層。
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS explore_space_objects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                space_key TEXT NOT NULL,
                item_id TEXT NOT NULL,
                x INTEGER NOT NULL,
                y INTEGER NOT NULL,
                variant INTEGER NOT NULL DEFAULT 0,
                placed_by INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_explore_space_objects_space ON explore_space_objects (space_key)"
        )
        # 物件的額外資料（JSON），例如掛畫掛的是哪個表情符號。舊資料庫補上這個欄位；原本的資料不變。
        object_columns = {row[1] for row in cursor.execute("PRAGMA table_info(explore_space_objects)")}
        if "data" not in object_columns:
            cursor.execute("ALTER TABLE explore_space_objects ADD COLUMN data TEXT")
        # 留言簿：留言屬於空間，不屬於某一件留言簿家具（收起來再擺回去，留言還在）。
        # 轉貼到 Discord 橋接頻道時記下訊息位置，遊戲裡刪除留言時一起刪掉。
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS explore_space_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                space_key TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                text TEXT NOT NULL,
                discord_channel_id INTEGER,
                discord_message_id INTEGER,
                created_at INTEGER NOT NULL
            )
        ''')
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_explore_space_notes_space ON explore_space_notes (space_key, id)"
        )
        # 共同成長：只存每個空間的總分鐘數，不存誰貢獻了多少
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS explore_space_growth (
                space_key TEXT PRIMARY KEY,
                minutes INTEGER NOT NULL DEFAULT 0
            )
        ''')
        # 最近來過的人（門牌卡片）：每人每個空間一筆，只留最近 7 天。
        # 其他伺服器來的訪客（is_member = 0）不存名字，只用來算人數。
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS explore_space_visits (
                space_key TEXT NOT NULL,
                user_id TEXT NOT NULL,
                name TEXT,
                is_member INTEGER NOT NULL,
                last_visit REAL NOT NULL,
                PRIMARY KEY (space_key, user_id)
            )
        ''')
        # 吉祥物：每個空間一隻。沒有這一列時用預設值（柴犬、預設名字、沒被摸過）。
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS explore_space_mascot (
                space_key TEXT PRIMARY KEY,
                species TEXT NOT NULL,
                name TEXT,
                hidden INTEGER NOT NULL DEFAULT 0,
                pets_total INTEGER NOT NULL DEFAULT 0,
                last_pet_at REAL
            )
        ''')
        # 誰摸過吉祥物：每人每個空間一筆，留 14 天。名字的規則和最近來過的人一樣：
        # 其他伺服器的訪客、選擇不被列出的人不存名字。
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS explore_mascot_pets (
                space_key TEXT NOT NULL,
                user_id TEXT NOT NULL,
                name TEXT,
                is_member INTEGER NOT NULL,
                last_counted REAL NOT NULL,
                last_at REAL NOT NULL,
                PRIMARY KEY (space_key, user_id)
            )
        ''')
        # 個人持有的東西（目前只有紀念品）：每人每種一件，不能交易、不會消失。
        # 擺在空間裡的那一件還是 explore_space_objects 的一列；收回只是從空間拿掉，持有不變。
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS explore_inventory (
                user_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                acquired_at REAL NOT NULL,
                PRIMARY KEY (user_id, item_id)
            )
        ''')
        # 個人房間：誰在同一個 Discord Activity（instance）裡登入過。登入時向 Discord 確認過本人在裡面才記；
        # joined_at 最早的是房東（在私訊開啟時大家落在他的房間）。留 2 天。
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS explore_activity_members (
                instance_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                name TEXT,
                joined_at REAL NOT NULL,
                seen_at REAL NOT NULL,
                PRIMARY KEY (instance_id, user_id)
            )
        ''')
        # 季節活動的拜年：活動期間誰和誰拜過年。兩個人只記一列（user_a 是 id 比較小的那個），
        # 用來數「和幾個不同的人拜過年」；活動結束 7 天後刪掉。
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS explore_season_greetings (
                season_id TEXT NOT NULL,
                user_a INTEGER NOT NULL,
                user_b INTEGER NOT NULL,
                greeted_at REAL NOT NULL,
                PRIMARY KEY (season_id, user_a, user_b)
            )
        ''')
        # 管子世界大草原的墓碑「按 F 致敬」：每人只算一次，用來顯示「已經有幾個人按過 F」。
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS explore_respects (
                user_id INTEGER PRIMARY KEY,
                paid_at REAL NOT NULL
            )
        ''')
        init_casino_tables(conn)
        explore_metrics.init_metrics_table(conn)
        conn.commit()


# --- Anonymous aggregate metrics (see explore_metrics.py for the privacy constraints) ---

_metrics = explore_metrics.MetricsBuffer(lambda: db.db_path, EXPLORE_BUILD_ID)


def _flush_metrics_at_exit() -> None:
    try:
        _metrics.flush()
    except Exception:
        pass


atexit.register(_flush_metrics_at_exit)


def _metrics_session_start(user_id: int, platform: str, connected_at: float | None = None) -> None:
    """Runs off the event loop: counts a session start and updates the last-active day."""
    try:
        at = datetime.datetime.fromtimestamp(connected_at, datetime.timezone.utc) if connected_at is not None else None
        day = explore_metrics.today_key(at)
        key = explore_metrics.LAST_SEEN_DAY_KEY
        with closing(db.get_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            last_seen = read_user_value(conn, 0, user_id, key)
            # A delayed connection from yesterday must never move the date backwards.
            if explore_metrics.bucket_return_gap(last_seen, day) != "same_day":
                write_user_value(conn, 0, user_id, key, day)
        explore_metrics.record_session_start(_metrics, platform, last_seen, day=day)
    except Exception as exc:
        log(f"Explore metrics session_start failed: {exc}", level=logging.DEBUG, module_name="Explore")


def _metrics_launch() -> None:
    """Counts one entry page load. Discord launches carry instance_id (and platform) in the query."""
    try:
        explore_metrics.record_launch(
            _metrics, request.args.get("platform"), bool(request.args.get("instance_id"))
        )
    except Exception as exc:
        log(f"Explore metrics launch failed: {exc}", level=logging.DEBUG, module_name="Explore")


def _metrics_switch_map(sess: dict | None, map_id) -> None:
    """Close the dwell timer of the session's previous map and start one for map_id."""
    if sess is None:
        return
    now = time.time()
    previous_map = sess.get("metrics_map_id")
    if previous_map == map_id:
        return
    since = sess.get("metrics_map_since")
    if previous_map is not None and since is not None:
        explore_metrics.record_map_dwell(_metrics, previous_map, now - since)
    sess["metrics_map_id"] = map_id
    sess["metrics_map_since"] = now if map_id is not None else None


def _metrics_session_end(sess: dict | None) -> None:
    if not sess:
        return
    try:
        _metrics_switch_map(sess, None)
        # Extend deduplication from disconnect, including after long visits.
        if sess.get("metrics_visit_id"):
            _metrics.remember_visit(sess["metrics_visit_id"])
        connected_at = sess.get("connected_at")
        if connected_at:
            explore_metrics.record_session_end(_metrics, sess.get("platform"), time.time() - connected_at)
    except Exception as exc:
        log(f"Explore metrics session_end failed: {exc}", level=logging.DEBUG, module_name="Explore")


# --- ASGI Socket.IO (real WebSocket under Hypercorn) ---

sio = socketio_asgi.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins="*",
    logger=False,
    engineio_logger=False,
)

# WsgiToAsgi 預設用 thread_sensitive 的 sync_to_async：外層是 async 時，所有 Flask 請求
# （整個網站，不只 Explore）都在同一條執行緒上排隊，一個要等 Discord 回應的登入就會擋住其他人。
# Explore 的處理函式不依賴執行緒：共享狀態都有 lock、語言用 ContextVar、資料庫每次開新連線，
# 所以 Explore 的路由改用專用的執行緒池。網站其他模組的路由維持原本的單一執行緒：
# 其中有些共享狀態（例如 Contribute／ServerWebVerify 的 token 表、投稿冷卻）沒有 lock，要先處理才能並行。
FLASK_WORKER_THREADS = 16
EXPLORE_PATH_PREFIXES = ("/api/explore/", "/explore/")
_flask_executor = ThreadPoolExecutor(max_workers=FLASK_WORKER_THREADS, thread_name_prefix="explore-flask")


class _ThreadPoolWsgiToAsgiInstance(WsgiToAsgiInstance):
    run_wsgi_app = SyncToAsync(
        WsgiToAsgiInstance.__dict__["run_wsgi_app"].func, thread_sensitive=False, executor=_flask_executor
    )


# Explore 的 HTTP 請求都是小 JSON（登入、存檔、商店、任務），用不到大內文。
# asgiref 的 WsgiToAsgi 會先把整個內文收完（超過 64 KiB 就寫進暫存檔）才交給 Flask，
# Hypercorn 的 wsgi_max_body_size 只管 WSGI 模式，所以上限要在這裡、收內文之前就擋。
EXPLORE_MAX_BODY_BYTES = 64 * 1024


class _BodyTooLarge(Exception):
    pass


def _declared_content_length(scope) -> int | None:
    for name, value in scope.get("headers") or ():
        if name.lower() == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


async def _send_body_too_large(send) -> None:
    body = b'{"error": "Request body too large"}'
    await send({
        "type": "http.response.start",
        "status": 413,
        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
    })
    await send({"type": "http.response.body", "body": body})


class ThreadPoolWsgiToAsgi(WsgiToAsgi):
    """和 WsgiToAsgi 相同，但路徑符合 prefixes 的請求在執行緒池裡跑，彼此不用排隊；其餘照舊。
    有給 max_body_bytes 時，這些請求的內文超過上限就直接回 413，不會整個收進來。"""

    def __init__(self, wsgi_application, prefixes=("/",), max_body_bytes=None):
        super().__init__(wsgi_application)
        self.prefixes = tuple(prefixes)
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope, receive, send):
        threaded = scope.get("type") == "http" and str(scope.get("path") or "").startswith(self.prefixes)
        instance = _ThreadPoolWsgiToAsgiInstance if threaded else WsgiToAsgiInstance
        limit = self.max_body_bytes if threaded else None
        if limit is not None:
            declared = _declared_content_length(scope)
            if declared is not None and declared > limit:
                await _send_body_too_large(send)
                return
            receive = self._limit_receive(receive, limit)
        try:
            await instance(self.wsgi_application)(scope, receive, send)
        except _BodyTooLarge:
            # 只會在收內文時發生，那時 Flask 還沒開始處理，也還沒送出任何回應
            await _send_body_too_large(send)

    @staticmethod
    def _limit_receive(receive, limit):
        received = 0

        async def limited():
            nonlocal received
            message = await receive()
            received += len(message.get("body") or b"")
            if received > limit:
                raise _BodyTooLarge()
            return message

        return limited


# Compose ASGI app: Socket.IO first, then fall through to Flask (WSGI wrapped into ASGI)
flask_asgi = ThreadPoolWsgiToAsgi(app, EXPLORE_PATH_PREFIXES, EXPLORE_MAX_BODY_BYTES)

# socketio_path must NOT start with '/'
asgi_app = socketio_asgi.ASGIApp(sio, other_asgi_app=flask_asgi, socketio_path="explore/socket.io")

# Music module integration (optional — graceful degradation when Music is absent)
try:
    import Music as _music_mod
    _music_available = True
except Exception:
    _music_mod = None
    _music_available = False

# Economy module integration (optional — skin shop & quest rewards use global currency)
try:
    import Economy as _economy_mod
    _economy_available = True
except Exception:
    _economy_mod = None
    _economy_available = False

activity_entry = ActivityEntry(
    name=app_commands.locale_str("explore space", i18n_key="cmd.explore.ctx.activity_entry.name"),
    description=app_commands.locale_str("Launch the Explore space", i18n_key="cmd.explore.ctx.activity_entry.desc"),
)

EXPLORE_SAVE_DATA_KEY = "explore_save_data"
EXPLORE_SAVE_ALLOWED_SWITCH_IDS = (
    3, 4
)
EXPLORE_SAVE_ALLOWED_VARIABLE_IDS = (
    # 第一章村莊任務的進度（遊戲端 SAVABLE_VARIABLE_IDS 列同樣的編號）：
    # 13 鼠患、14 快遞、15 高麗菜、16 高麗菜線索。任務完成與否仍以伺服器的 explore_quests 為準。
    13, 14, 15, 16,
    # 第二章：18 主線、19 樂團、20 台詞卡、21 功德、22 數字論證、23 找到的貓、24 笑聲、25 其他小事、
    # 27 首映會剪的那一段。都只是劇情進度與收藏，任務完成一樣以 explore_quests 為準。
    18, 19, 20, 21, 22, 23, 24, 25, 27,
)


# --- Auth (Explore API) ---

# auth_token -> {user_id:int, username:str, guild_ids:set[str], issued_at:float, expires_at:float}
auth_tokens = {}
AUTH_TOKEN_TTL_SECONDS = 60 * 60 * 24  # 24h
_auth_lock = threading.Lock()
# Discord lookups that can run side by side during login (see explore_auth_session).
_login_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="explore-login")

# --- 登入入口的流量上限 ---
# 登入端點會把請求帶來的 code／token 轉給 Discord 驗證，假的 token 會讓 Discord 回 401。
# Discord 對同一個 IP「10 分鐘內 10,000 個 401／403／429」會暫時封鎖整個 IP，bot 本身也用這個 IP，
# 所以要限制登入轉給 Discord 的速度。活動的請求都經過 Discord 的代理，看不到玩家 IP，只能整體計算。
# 一次登入最多送兩個可能被拒的請求（身分和伺服器清單），每秒 3 次 → 10 分鐘最多約 3,700 個。
LOGIN_RATE_PER_SECOND = 3.0
LOGIN_RATE_BURST = 60
# Discord 回應慢時，登入會一直佔著 Explore 的執行緒；最多佔一半，開機、素材和存檔還有執行緒可用。
LOGIN_MAX_CONCURRENT = FLASK_WORKER_THREADS // 2


class _TokenBucket:
    def __init__(self, rate: float, burst: int, clock=time.monotonic):
        self.rate = float(rate)
        self.burst = float(burst)
        self.clock = clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.tokens = self.burst
            self.updated = self.clock()

    def take(self) -> float:
        """拿一個額度。拿到回傳 0，拿不到回傳還要等幾秒。"""
        with self._lock:
            now = self.clock()
            self.tokens = min(self.burst, self.tokens + max(0.0, now - self.updated) * self.rate)
            self.updated = now
            if self.tokens >= 1:
                self.tokens -= 1
                return 0.0
            return (1 - self.tokens) / self.rate


_login_bucket = _TokenBucket(LOGIN_RATE_PER_SECOND, LOGIN_RATE_BURST)
_login_slots = threading.BoundedSemaphore(LOGIN_MAX_CONCURRENT)


def _login_entry_guard(fn):
    """會把玩家給的憑證轉給 Discord 的端點都要經過這裡。被擋時回 503／429（不是 401），
    用戶端的重新驗證會把它當成暫時失敗，稍後再試。"""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not _login_slots.acquire(blocking=False):
            return jsonify({"error": "Login is busy"}), 503, {"Retry-After": "1"}
        try:
            wait = _login_bucket.take()
            if wait > 0:
                return jsonify({"error": "Too many logins"}), 429, {"Retry-After": str(max(1, math.ceil(wait)))}
            return fn(*args, **kwargs)
        finally:
            _login_slots.release()
    return wrapper


def _cleanup_auth_tokens() -> None:
    now = time.time()
    with _auth_lock:
        expired = [t for t, v in auth_tokens.items() if v.get('expires_at', 0) <= now]
        for t in expired:
            del auth_tokens[t]


def _parse_bearer_token(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    if value.lower().startswith('bearer '):
        return value.split(' ', 1)[1].strip() or None
    return value


def _get_explore_auth_token_from_request() -> str | None:
    # Prefer Authorization: Bearer <auth_token>
    token = _parse_bearer_token(request.headers.get('Authorization'))
    if token:
        return token
    # Fallback header
    token = request.headers.get('X-Auth-Token')
    return token.strip() if token else None


def _require_explore_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        _cleanup_auth_tokens()
        token = _get_explore_auth_token_from_request()
        if not token:
            return jsonify({'error': 'Unauthorized'}), 401
        with _auth_lock:
            entry = auth_tokens.get(token)
        if not entry:
            return jsonify({'error': 'Unauthorized'}), 401
        g.explore_user = entry
        g.explore_auth_token = token
        # The player's Yee Bot language, not the browser's Accept-Language.
        with i18n.use_locale(entry.get('locale') or i18n.DEFAULT_LOCALE):
            return fn(*args, **kwargs)
    return wrapper


def _verify_discord_user_token(discord_token: str) -> dict | None:
    # Accept raw token, or a full Authorization header value.
    header_value = discord_token.strip()
    if not (header_value.lower().startswith('bearer ') or header_value.lower().startswith('bot ')):
        header_value = f"Bearer {header_value}"
    try:
        r = requests.get(
            "https://discord.com/api/users/@me",
            headers={"Authorization": header_value},
            timeout=10,
        )
        if r.status_code != 200:
            return None
        return r.json()
    except Exception:
        return None


def _fetch_discord_user_guild_ids(discord_token: str) -> set[str]:
    header_value = discord_token.strip()
    if not (header_value.lower().startswith('bearer ') or header_value.lower().startswith('bot ')):
        header_value = f"Bearer {header_value}"
    try:
        r = requests.get(
            "https://discord.com/api/users/@me/guilds",
            headers={"Authorization": header_value},
            timeout=10,
        )
        if r.status_code != 200:
            return set()
        return {str(g.get('id')) for g in r.json() if g.get('id') is not None}
    except Exception:
        return set()


def _fetch_discord_user_guild_ids_result(discord_token: str) -> tuple[bool, set[str]]:
    header_value = discord_token.strip()
    if not (header_value.lower().startswith('bearer ') or header_value.lower().startswith('bot ')):
        header_value = f"Bearer {header_value}"
    try:
        r = requests.get(
            "https://discord.com/api/users/@me/guilds",
            headers={"Authorization": header_value},
            timeout=10,
        )
        if r.status_code != 200:
            return False, set()
        return True, {str(g.get('id')) for g in r.json() if g.get('id') is not None}
    except Exception:
        return False, set()


def _resolve_explore_locale(user_id: int) -> str:
    """The language Yee Bot would use for this user: personal setting, then their Discord language."""
    try:
        return i18n.resolve_locale(user_id=int(user_id))
    except Exception:
        return i18n.DEFAULT_LOCALE


def _issue_explore_auth_token(
    user_id: int, username: str, guild_ids: set[str], discord_token: str | None = None, instance_id: str | None = None,
) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _auth_lock:
        auth_tokens[token] = {
            'user_id': int(user_id),
            'username': username,
            # Resolved once per login so the game client and the API answer in the same language.
            'locale': _resolve_explore_locale(user_id),
            'guild_ids': set(guild_ids),
            'discord_token': str(discord_token).strip() if discord_token else None,
            # 登入時向 Discord 確認過本人在裡面的 Activity instance（個人房間的訪客權限看這個）；沒確認到是 None
            'instance_id': instance_id,
            'issued_at': now,
            'expires_at': now + AUTH_TOKEN_TTL_SECONDS,
        }
    return token


# --- Presence (in-space counts) ---

# guild_id(str) -> set[user_id(str)]
space_presence: dict[str, set[str]] = {}
_presence_lock = threading.Lock()

# guild_id(str) -> {user_id(str): {user_id,name,skin_id,x,y}}
space_players: dict[str, dict[str, dict]] = {}
# space_players 裡只給伺服器自己用、不放進 room_state 的欄位
_PLAYER_PRIVATE_FIELDS = frozenset({"member"})

# sid -> {'user_id': str, 'guild_id': str|None, 'music_guild_id': str|None}
socket_sessions: dict[str, dict] = {}
_session_lock = threading.Lock()


def _parse_token_from_query(environ: dict) -> str | None:
    qs = environ.get("QUERY_STRING") or ""
    if not qs:
        return None
    parsed = urllib.parse.parse_qs(qs)
    token_values = parsed.get("token") or []
    if not token_values:
        return None
    t = str(token_values[0]).strip()
    return t or None


def _auth_token_valid(token: str | None, now: float | None = None) -> bool:
    if not token:
        return False
    now = time.time() if now is None else now
    with _auth_lock:
        entry = auth_tokens.get(token)
        return bool(entry and entry.get("expires_at", 0) > now)


def _get_socket_session(sid: str) -> dict | None:
    """連線的 session；登入 token 過期或被移除後就不算數（連上之後 token 一樣會到期）。"""
    with _session_lock:
        sess = socket_sessions.get(sid)
    if sess is None or not _auth_token_valid(sess.get("auth_token")):
        return None
    return sess


def _socket_room(sess: dict | None) -> str | None:
    """
    The room this socket actually joined through on_join (which enforces the access checks).
    Room-scoped events must use this instead of a client-supplied guild_id; otherwise any
    authenticated client could act inside a guild it never joined.
    """
    if not sess:
        return None
    room = sess.get("guild_id")
    return str(room) if room else None


def _music_room_name(guild_id: int | str) -> str:
    return f"music:{guild_id}"


async def _set_socket_music_room(sid: str, guild_id: int | str | None) -> None:
    previous_guild_id = None
    next_guild_id = str(guild_id) if guild_id is not None else None

    with _session_lock:
        sess = socket_sessions.get(sid)
        if not sess:
            return
        previous_guild_id = sess.get("music_guild_id")
        sess["music_guild_id"] = next_guild_id

    if previous_guild_id and previous_guild_id != next_guild_id:
        await sio.leave_room(sid, _music_room_name(previous_guild_id))
    if next_guild_id and previous_guild_id != next_guild_id:
        await sio.enter_room(sid, _music_room_name(next_guild_id))

# --- Helper Functions ---

_DISCORD_INVITE_CODE_RE = re.compile(r"^[A-Za-z0-9-]+$")


def _default_explore_server_config() -> dict:
    return {
        "enabled": True,
        "is_public": False,
        "map_type": 1,
        "require_join": False,
        "invite_link": None,
        # 預設只有管理員能佈置空間；管理員可以在遊戲裡開放給成員。
        "member_decor": False,
        # 語音看板顯示誰在語音頻道（只給看得到那些頻道的成員）；管理員可以在看板的卡片裡關掉。
        "voice_board": True,
    }


def _normalize_explore_server_config(value) -> dict:
    config_value = _default_explore_server_config()
    if isinstance(value, dict):
        config_value.update(value)
    config_value["enabled"] = bool(config_value.get("enabled"))
    config_value["is_public"] = bool(config_value.get("is_public"))
    config_value["require_join"] = bool(config_value.get("require_join"))
    config_value["member_decor"] = bool(config_value.get("member_decor"))
    config_value["voice_board"] = bool(config_value.get("voice_board", True))
    invite_link = str(config_value.get("invite_link") or "").strip()
    config_value["invite_link"] = invite_link or None
    return config_value


def _save_explore_server_config(guild_id: int, guild_config: dict) -> dict:
    normalized = _normalize_explore_server_config(guild_config)
    set_server_config(guild_id, "explore_config", normalized)
    return normalized


# 會影響誰能待在空間裡的設定；改了就要重新檢查已經在空間裡的連線
EXPLORE_ACCESS_KEYS = ("enabled", "is_public", "require_join")


def _update_explore_server_config(guild_id: int, **changes) -> dict:
    guild_config = get_explore_server(guild_id)
    before = {key: guild_config.get(key) for key in EXPLORE_ACCESS_KEYS}
    guild_config.update(changes)
    saved = _save_explore_server_config(guild_id, guild_config)
    if any(saved.get(key) != before[key] for key in EXPLORE_ACCESS_KEYS):
        _schedule_access_check(guild_id)
    return saved


def _normalize_discord_invite_url(value: str | None) -> str | None:
    raw_value = str(value or "").strip()
    if not raw_value:
        return None
    if "://" not in raw_value:
        raw_value = f"https://{raw_value.lstrip('/')}"
    try:
        parsed = urllib.parse.urlparse(raw_value)
    except Exception:
        return None

    host = (parsed.netloc or "").lower()
    path_parts = [segment for segment in (parsed.path or "").split("/") if segment]
    invite_code = None

    if host in {"discord.gg", "www.discord.gg"} and path_parts:
        invite_code = path_parts[0]
    elif host in {"discord.com", "www.discord.com", "discordapp.com", "www.discordapp.com"}:
        if len(path_parts) >= 2 and path_parts[0].lower() == "invite":
            invite_code = path_parts[1]

    if not invite_code or not _DISCORD_INVITE_CODE_RE.fullmatch(invite_code):
        return None
    return f"https://discord.gg/{invite_code}"


def _get_explore_bot_member(guild: discord.Guild) -> discord.Member | None:
    member = getattr(guild, "me", None)
    if member is not None:
        return member
    if bot.user is None:
        return None
    return guild.get_member(bot.user.id)


def _find_explore_invite_channel(guild: discord.Guild) -> discord.abc.GuildChannel | None:
    bot_member = _get_explore_bot_member(guild)
    if bot_member is None:
        return None
    for channel in guild.text_channels:
        try:
            permissions = channel.permissions_for(bot_member)
        except Exception:
            continue
        if permissions.view_channel and permissions.create_instant_invite:
            return channel
    return None


async def _create_explore_invite_link(guild: discord.Guild) -> str | None:
    channel = _find_explore_invite_channel(guild)
    if channel is None:
        return None
    try:
        invite = await channel.create_invite(
            max_age=0,
            max_uses=0,
            unique=False,
            reason="Enable Explore require-join",
        )
    except (discord.Forbidden, discord.HTTPException):
        return None
    return getattr(invite, "url", None)


async def _validate_explore_invite_link(
    guild: discord.Guild,
    invite_link: str | None,
) -> tuple[str | None, str | None]:
    normalized = _normalize_discord_invite_url(invite_link)
    if not normalized:
        return None, t("explore.err.invalid_invite_format")
    try:
        invite = await bot.fetch_invite(normalized)
    except discord.NotFound:
        return None, t("explore.err.invite_not_found")
    except discord.HTTPException:
        return None, t("explore.err.invite_verify_failed")

    invite_guild = getattr(invite, "guild", None)
    if invite_guild is None or invite_guild.id != guild.id:
        return None, t("explore.err.invite_wrong_guild")

    resolved_url = getattr(invite, "url", None) or normalized
    return resolved_url, None


async def _resolve_explore_require_join_invite_link(
    guild: discord.Guild,
    invite_link: str | None,
    fallback_invite_link: str | None = None,
) -> tuple[str | None, str | None, bool]:
    candidate_link = str(invite_link or "").strip() or fallback_invite_link
    if candidate_link:
        resolved_link, error_message = await _validate_explore_invite_link(guild, candidate_link)
        if resolved_link:
            return resolved_link, None, False
        if invite_link:
            return None, error_message, False

    created_link = await _create_explore_invite_link(guild)
    if created_link:
        return created_link, None, True
    return None, t("explore.err.cannot_create_invite"), False


def _is_explore_server_member(guild_id: int | str, guild_ids: set[str]) -> bool:
    return str(guild_id) in {str(x) for x in (guild_ids or set())}


def _is_bot_owner(user_id: int | str) -> bool:
    try:
        owners = config("owners") or []
        return int(user_id) in {int(x) for x in owners}
    except Exception:
        return False


def _is_explore_guild_admin(guild_id: int | str, user_id: int | str) -> bool:
    """Server-side admin check via the bot's member cache. 'world' is owner-only."""
    if str(guild_id) == "world":
        return _is_bot_owner(user_id)
    try:
        guild = bot.get_guild(int(guild_id))
    except (TypeError, ValueError):
        return False
    if not guild:
        return False
    try:
        member = guild.get_member(int(user_id))
    except (TypeError, ValueError):
        return False
    if not member:
        return False
    perms = member.guild_permissions
    return bool(perms.administrator or perms.manage_guild)


def _can_access_explore_server(server: dict, guild_id: int | str, guild_ids: set[str]) -> bool:
    if not server or not server.get("enabled"):
        return False
    if _is_explore_server_member(guild_id, guild_ids):
        return True
    if not server.get("is_public"):
        return False
    return not server.get("require_join")


def _refresh_explore_auth_guild_ids(auth_token: str | None) -> set[str] | None:
    if not auth_token:
        return None
    with _auth_lock:
        entry = auth_tokens.get(auth_token)
        if not entry:
            return None
        existing_guild_ids = set(entry.get("guild_ids") or [])
        discord_token = entry.get("discord_token")

    if not discord_token:
        return existing_guild_ids

    ok, guild_ids = _fetch_discord_user_guild_ids_result(str(discord_token))
    if not ok:
        return existing_guild_ids

    with _auth_lock:
        current_entry = auth_tokens.get(auth_token)
        if current_entry:
            current_entry["guild_ids"] = set(guild_ids)
    return set(guild_ids)


def _get_request_explore_guild_ids(refresh: bool = False) -> set[str]:
    guild_ids = set(g.explore_user.get("guild_ids") or [])
    if refresh:
        refreshed = _refresh_explore_auth_guild_ids(getattr(g, "explore_auth_token", None))
        if refreshed is not None:
            guild_ids = set(refreshed)
            g.explore_user["guild_ids"] = set(guild_ids)

    if not guild_ids:
        uid = int(g.explore_user["user_id"])
        for guild in bot.guilds:
            try:
                if guild.get_member(uid):
                    guild_ids.add(str(guild.id))
            except Exception:
                pass
        g.explore_user["guild_ids"] = set(guild_ids)
    return guild_ids


def _refresh_socket_membership(sid: str) -> tuple[set[str], bool]:
    """
    重新向 Discord 查玩家加入的伺服器。回傳 (伺服器 id, 有沒有真的查到)。
    查詢失敗（或沒有 Discord token 可查）時回傳舊清單和 False：舊清單可能已經過時，
    受限的空間不能只靠它放行（見 on_join）。
    """
    with _session_lock:
        sess = socket_sessions.get(sid)
        if not sess:
            return set(), False
        auth_token = sess.get("auth_token")
        existing = {str(x) for x in (sess.get("guild_ids") or [])}

    with _auth_lock:
        entry = auth_tokens.get(auth_token) if auth_token else None
        discord_token = entry.get("discord_token") if entry else None
    if not discord_token:
        return existing, False
    ok, guild_ids = _fetch_discord_user_guild_ids_result(str(discord_token))
    if not ok:
        return existing, False

    refreshed_list = sorted(str(x) for x in guild_ids)
    with _auth_lock:
        current_entry = auth_tokens.get(auth_token)
        if current_entry:
            current_entry["guild_ids"] = set(refreshed_list)
    with _session_lock:
        sess = socket_sessions.get(sid)
        if sess is not None:
            sess["guild_ids"] = refreshed_list
    return set(refreshed_list), True


def _refresh_socket_session_guild_ids(sid: str) -> set[str]:
    return _refresh_socket_membership(sid)[0]


MEMBER_LOOKUP_TIMEOUT_SECONDS = 5.0


async def _lookup_guild_member(guild_id: int | str, user_id: int | str):
    """
    由 bot 查玩家是不是這個伺服器的成員。回傳 (是不是成員, member)；查不出結果（逾時、API 錯誤、
    bot 不在伺服器裡）時第一個值是 None。bot 開機時不載入全部成員（chunk_guilds_at_startup=False），
    所以快取裡沒有時用 query_members 向 gateway 查，查到的成員會放進快取，之後算頻道權限也用得到。
    """
    try:
        guild = bot.get_guild(int(guild_id))
        member_id = int(user_id)
    except (TypeError, ValueError):
        return None, None
    if guild is None:
        return None, None
    member = guild.get_member(member_id)
    if member is not None:
        return True, member
    try:
        found = await asyncio.wait_for(
            guild.query_members(user_ids=[member_id], cache=True), MEMBER_LOOKUP_TIMEOUT_SECONDS
        )
    except Exception as exc:
        log(f"Explore member lookup failed for guild {guild_id}: {exc}", level=logging.WARNING, module_name="Explore")
        return None, None
    member = next((m for m in found or [] if getattr(m, "id", None) == member_id), None)
    return member is not None, member


def _forget_guild_membership(guild_id: int | str, user_id: int | str) -> None:
    """玩家離開伺服器：從他的登入資料與每條連線的伺服器清單裡拿掉這個伺服器。"""
    gid, uid = str(guild_id), str(user_id)
    with _auth_lock:
        for entry in auth_tokens.values():
            if str(entry.get("user_id")) == uid:
                entry["guild_ids"] = {str(x) for x in (entry.get("guild_ids") or set()) if str(x) != gid}
    with _session_lock:
        for sess in socket_sessions.values():
            if str(sess.get("user_id")) == uid:
                sess["guild_ids"] = [str(x) for x in (sess.get("guild_ids") or []) if str(x) != gid]


# --- 撤銷已經在空間裡的連線 ---
# 權限在 join 時檢查；之後設定改了、玩家離開伺服器、登入 token 到期，都要把已經在裡面的連線請出去，
# 不然他們會繼續收到房間的廣播與橋接聊天。三個時機：設定變更（_update_explore_server_config）、
# 成員離開（on_raw_member_remove）、每分鐘的背景迴圈（_growth_loop，順便處理 token 到期）。

def _socket_access_problem(sess: dict, servers: dict | None = None) -> dict | None:
    """這條連線還能不能待在它的房間；不行時回傳要送給玩家的 error（和 on_join 拒絕時一樣）。"""
    if not _auth_token_valid(sess.get("auth_token")):
        return {"message": "Session expired"}
    gid = _socket_room(sess)
    if not gid or gid == "world":
        return None
    owner = home_owner_id(gid)
    if owner is not None:
        if can_enter_home(owner, sess.get("user_id"), sess.get("instance_id")):
            return None
        return {"message": "Forbidden", "guild_id": gid}
    servers = {} if servers is None else servers
    if gid not in servers:
        try:
            servers[gid] = get_explore_server(int(gid))
        except Exception:
            servers[gid] = None
    server = servers[gid]
    if not server or not server.get("enabled"):
        return {"message": "Server not enabled", "guild_id": gid}
    if gid in {str(x) for x in (sess.get("guild_ids") or [])}:
        return None
    if server.get("require_join"):
        return {"message": "Membership required", "guild_id": gid, "invite_link": server.get("invite_link")}
    if not server.get("is_public"):
        return {"message": "Forbidden", "guild_id": gid}
    return None


async def _evict_from_space(sid: str, guild_id: str, error: dict) -> bool:
    """把連線請出房間（玩家端收到 error 會回到大廳）。連線已經換到別的房間時不動。"""
    with _session_lock:
        sess = socket_sessions.get(sid)
        if not sess or str(sess.get("guild_id") or "") != str(guild_id):
            return False
        if sess.get("join_target") == guild_id:
            sess["navigation"] += 1
            sess["join_target"] = None
        _metrics_switch_map(sess, None)
        sess["guild_id"] = None
        uid = str(sess.get("user_id"))
        in_music_room = str(sess.get("music_guild_id") or "") == str(guild_id)
    await sio.leave_room(sid, guild_id)
    if in_music_room:
        await _set_socket_music_room(sid, None)
    removed = _remove_user_from_space(guild_id, uid)
    await sio.emit("error", error, to=sid)
    if removed:
        await sio.emit("user_left", {"guild_id": guild_id, "user_id": uid}, room=guild_id, skip_sid=sid)
    return True


async def _revalidate_space_sockets(guild_id: str | None = None) -> None:
    """重新檢查連線（guild_id=None 是全部）：不能再待的請出房間，token 過期的斷線。"""
    with _session_lock:
        targets = [
            (sid, dict(sess))
            for sid, sess in socket_sessions.items()
            if guild_id is None or str(sess.get("guild_id") or "") == str(guild_id)
        ]
    if not targets:
        return

    def judge():
        servers = {}
        return [(sid, sess, _socket_access_problem(sess, servers)) for sid, sess in targets]

    for sid, sess, error in await asyncio.to_thread(judge):
        if not error:
            continue
        if error["message"] == "Session expired":
            await sio.emit("error", error, to=sid)
            await sio.disconnect(sid)  # disconnect 事件會把玩家移出空間
        else:
            await _evict_from_space(sid, _socket_room(sess), error)


_access_check_tasks: set = set()


def _schedule_access_check(guild_id) -> None:
    """設定改了：盡快重新檢查這個空間裡的連線。從事件迴圈或其他執行緒呼叫都可以；排不進去時由每分鐘的檢查補上。"""
    coro = _revalidate_space_sockets(str(guild_id))
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    try:
        if loop is not None:
            task = loop.create_task(coro)
            _access_check_tasks.add(task)
            task.add_done_callback(_access_check_tasks.discard)
        else:
            asyncio.run_coroutine_threadsafe(coro, bot.loop)
    except Exception as exc:
        coro.close()
        log(f"Explore access check not scheduled for guild {guild_id}: {exc}", level=logging.WARNING, module_name="Explore")


async def _on_member_left(guild_id: int | str, user_id: int | str) -> None:
    _forget_guild_membership(guild_id, user_id)
    await _revalidate_space_sockets(str(guild_id))


def _build_explore_server_payload(guild: discord.Guild, server: dict, viewer_guild_ids: set[str], viewer_user_id: int | str | None = None) -> dict:
    gid = str(guild.id)
    is_member = _is_explore_server_member(gid, viewer_guild_ids)
    with _presence_lock:
        in_space = len(space_presence.get(gid, set()))
    return {
        "id": gid,
        "name": guild.name,
        "icon_url": "/api/explore/icon/guild/" + gid if guild.icon else None,
        "member_count": int(getattr(guild, "member_count", 0) or 0),
        "in_space_count": in_space,
        "is_public": bool(server.get("is_public")),
        "require_join": bool(server.get("require_join")),
        "invite_link": server.get("invite_link"),
        "is_member": is_member,
        "can_enter": _can_access_explore_server(server, gid, viewer_guild_ids),
        "can_edit": _is_explore_guild_admin(gid, viewer_user_id) if viewer_user_id is not None else False,
    }


def get_explore_server(guild_id: int):
    return _normalize_explore_server_config(
        get_server_config(
            guild_id,
            "explore_config",
            _default_explore_server_config(),
        )
    )


def toggle_explore_server(guild_id: int, enabled: bool):
    _update_explore_server_config(guild_id, enabled=enabled)


def set_explore_privacy(guild_id: int, is_public: bool):
    _update_explore_server_config(guild_id, is_public=is_public)


# --- Skins ---
# Skin id format: "<CharacterSheet>:<index>" (index 0-7 within the sheet).
# Sheets must exist in Explore/img/characters/. price 0 = free.
EXPLORE_OWNED_SKINS_KEY = "explore_owned_skins"
DEFAULT_SKIN_ID = "Actor1:0"

SKIN_CATALOG: list[dict] = [
    # 免費基本款
    {"id": "Actor1:0", "name": "explore.skin.hero", "price": 0},
    {"id": "Actor1:1", "name": "explore.skin.warrior", "price": 0},
    {"id": "Actor1:2", "name": "explore.skin.martial_artist", "price": 0},
    {"id": "Actor1:3", "name": "explore.skin.thief", "price": 0},
    {"id": "Actor1:4", "name": "explore.skin.heroine", "price": 0},
    {"id": "Actor1:5", "name": "explore.skin.female_warrior", "price": 0},
    {"id": "Actor1:6", "name": "explore.skin.female_martial_artist", "price": 0},
    {"id": "Actor1:7", "name": "explore.skin.female_thief", "price": 0},
    {"id": "Actor2:0", "name": "explore.skin.monk", "price": 0},
    {"id": "Actor2:1", "name": "explore.skin.mage", "price": 0},
    {"id": "Actor2:2", "name": "explore.skin.sage", "price": 0},
    {"id": "Actor2:3", "name": "explore.skin.merchant", "price": 0},
    # 村民系列(便宜)
    {"id": "People1:0", "name": "explore.skin.villager_man", "price": 50},
    {"id": "People1:1", "name": "explore.skin.villager_woman", "price": 50},
    {"id": "People1:6", "name": "explore.skin.old_man", "price": 50},
    {"id": "People1:7", "name": "explore.skin.old_woman", "price": 50},
    {"id": "People2:2", "name": "explore.skin.noble", "price": 120},
    {"id": "People2:3", "name": "explore.skin.noblewoman", "price": 120},
    {"id": "People4:4", "name": "explore.skin.king", "price": 300},
    {"id": "People4:5", "name": "explore.skin.queen", "price": 300},
    # 科幻系列
    {"id": "SF_Actor1:0", "name": "explore.skin.astronaut_a", "price": 200},
    {"id": "SF_Actor1:1", "name": "explore.skin.astronaut_b", "price": 200},
    {"id": "SF_Actor2:0", "name": "explore.skin.robot", "price": 250},
    {"id": "SF_Actor3:0", "name": "explore.skin.alien", "price": 250},
    {"id": "SF_People1:0", "name": "explore.skin.space_citizen", "price": 150},
    # 怪物/特殊系列(貴)
    {"id": "Evil:0", "name": "explore.skin.demon_minion", "price": 500},
    {"id": "Evil:4", "name": "explore.skin.reaper", "price": 800},
    {"id": "Monster:0", "name": "explore.skin.slime", "price": 400},
    {"id": "Monster:2", "name": "explore.skin.bat", "price": 400},
    {"id": "Nature:0", "name": "explore.skin.fairy", "price": 600},
    {"id": "Meme:0", "name": "explore.skin.meme_guy", "price": 1000},
]

_SKIN_BY_ID: dict[str, dict] = {s["id"]: s for s in SKIN_CATALOG}


def _skin_name(skin: dict, *, locale: str | None = None) -> str:
    return t(skin["name"], locale=locale)


# 舊版皮膚 id(純數字)→ 新格式的對照
_LEGACY_SKIN_MAP = {"1": DEFAULT_SKIN_ID}


def _normalize_skin_id(skin_id) -> str:
    sid = str(skin_id or "").strip()
    sid = _LEGACY_SKIN_MAP.get(sid, sid)
    if sid not in _SKIN_BY_ID:
        return DEFAULT_SKIN_ID
    return sid


def get_user_skin(user_id: int):
    return _normalize_skin_id(get_user_data(0, user_id, "explore_skin_data", DEFAULT_SKIN_ID))

def set_user_skin(user_id: int, skin_data: str):
    set_user_data(0, user_id, "explore_skin_data", _normalize_skin_id(skin_data))


def get_user_owned_skins(user_id: int) -> set[str]:
    raw = get_user_data(0, user_id, EXPLORE_OWNED_SKINS_KEY, [])
    owned = {str(x) for x in raw} if isinstance(raw, list) else set()
    # 免費皮膚人人都有
    owned.update(s["id"] for s in SKIN_CATALOG if not s.get("price"))
    return owned


def add_user_owned_skin(user_id: int, skin_id: str) -> None:
    raw = get_user_data(0, user_id, EXPLORE_OWNED_SKINS_KEY, [])
    owned = [str(x) for x in raw] if isinstance(raw, list) else []
    if str(skin_id) not in owned:
        owned.append(str(skin_id))
        set_user_data(0, user_id, EXPLORE_OWNED_SKINS_KEY, owned)


def user_owns_skin(user_id: int, skin_id: str) -> bool:
    sid = str(skin_id or "").strip()
    sid = _LEGACY_SKIN_MAP.get(sid, sid)
    skin = _SKIN_BY_ID.get(sid)
    if not skin:
        return False
    if not skin.get("price"):
        return True
    return sid in get_user_owned_skins(user_id)


# --- XP / Level ---

EXPLORE_XP_KEY = "explore_xp"
CHAT_XP_AMOUNT = 2
CHAT_XP_COOLDOWN_SECONDS = 30
EMOTE_XP_AMOUNT = 1
EMOTE_XP_COOLDOWN_SECONDS = 60

# user_id(str) -> {"chat": last_ts, "emote": last_ts}
_xp_cooldowns: dict[str, dict[str, float]] = {}
_xp_lock = threading.Lock()


def get_user_xp(user_id: int) -> int:
    try:
        return max(0, int(get_user_data(0, user_id, EXPLORE_XP_KEY, 0) or 0))
    except (TypeError, ValueError):
        return 0


def xp_to_level(xp: int) -> int:
    """Lv.1 起跳;每級所需 XP 平方成長 (Lv n 需要 25*(n-1)^2)。"""
    return int(math.sqrt(max(0, int(xp)) / 25)) + 1


def get_user_level(user_id: int) -> int:
    return xp_to_level(get_user_xp(user_id))


def _add_xp_in(conn, user_id: int, amount: int) -> tuple[int, int, bool]:
    """The caller owns a write transaction, shared with the quest payout if applicable."""
    old_xp = max(0, int(read_user_value(conn, 0, user_id, EXPLORE_XP_KEY, 0) or 0))
    new_xp = old_xp + amount
    if amount:
        write_user_value(conn, 0, user_id, EXPLORE_XP_KEY, new_xp)
    level = xp_to_level(new_xp)
    return new_xp, level, level > xp_to_level(old_xp)


def add_user_xp(user_id: int, amount: int, *, source: str | None = None, cooldown: float = 0.0) -> tuple[int, int, bool]:
    """
    Add XP with an optional per-source cooldown.
    Returns (xp, level, leveled_up). When on cooldown, returns current values unchanged.
    """
    amount = int(amount)
    uid = str(user_id)
    if amount <= 0:
        xp = get_user_xp(user_id)
        return xp, xp_to_level(xp), False

    reserved_at = None
    if source and cooldown > 0:
        with _xp_lock:
            now = time.time()
            per_user = _xp_cooldowns.setdefault(uid, {})
            if now - per_user.get(source, 0.0) >= cooldown:
                per_user[source] = reserved_at = now
        if reserved_at is None:
            xp = get_user_xp(user_id)
            return xp, xp_to_level(xp), False

    try:
        with closing(db.get_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            return _add_xp_in(conn, user_id, amount)
    except Exception as exc:
        if reserved_at is not None:
            with _xp_lock:
                if per_user.get(source) == reserved_at:
                    per_user.pop(source, None)
        log(f"Explore XP write failed: {type(exc).__name__}", level=logging.WARNING, module_name="Explore")
        xp = get_user_xp(user_id)
        return xp, xp_to_level(xp), False


async def _broadcast_level_up(guild_id: str, user_id: str, level: int) -> None:
    await sio.emit(
        "level_up",
        {"guild_id": str(guild_id), "user_id": str(user_id), "level": int(level)},
        room=str(guild_id),
    )


# --- Chat (in-space chat room with filter + Discord bridge) ---

CHAT_MAX_LENGTH = 200
CHAT_HISTORY_SIZE = 50
CHAT_RATE_LIMIT_SECONDS = 1.0
CHAT_BLOCKLIST_CONFIG_KEY = "explore_chat_blocklist"
CHAT_CHANNEL_CONFIG_KEY = "explore_chat_channel"

# 內建禁字詞庫(中英俄羅斯基本款,管理員可用指令補充)
# i18n: skip-start (word filter list, matched against user input regardless of locale)
BUILTIN_BANNED_WORDS = [
    # 英文
    "fuck", "shit", "bitch", "asshole", "cunt", "faggot", "nigger", "nigga",
    "retard", "dickhead", "motherfucker",
    # 中文
    "幹你娘", "幹您娘", "操你媽", "肏你媽", "操你妈", "干你娘", "他媽的", "他妈的",
    "媽的", "妈的", "靠北", "靠杯", "雞掰", "機掰", "北七", "白癡", "白痴",
    "智障", "腦殘", "脑残", "垃圾人", "去死", "婊子", "賤人", "贱人", "傻逼",
    "沙比", "煞筆", "傻屄", "尼瑪", "你妈死了", "妳媽死了",
]
# i18n: skip-end

# guild_id(str) -> deque of chat message dicts
_chat_history: dict[str, deque] = {}
_chat_lock = threading.Lock()

# user_id(str) -> last chat timestamp (rate limit)
_chat_last_sent: dict[str, float] = {}


def _get_guild_banned_words(guild_id: str) -> list[str]:
    if guild_id == "world":
        return []
    try:
        raw = get_server_config(int(guild_id), CHAT_BLOCKLIST_CONFIG_KEY, [])
    except (TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    return [str(w).strip() for w in raw if str(w).strip()]


def filter_chat_text(text: str, guild_id: str = "world") -> tuple[str, bool]:
    """
    Mask banned words (builtin + per-guild custom) with '*'.
    Returns (filtered_text, was_filtered).
    """
    filtered = str(text)
    was_filtered = False
    words = BUILTIN_BANNED_WORDS + _get_guild_banned_words(guild_id)
    # 長詞優先,避免短詞先遮蔽壞掉長詞比對
    for word in sorted(set(words), key=len, reverse=True):
        if not word:
            continue
        pattern = re.compile(re.escape(word), re.IGNORECASE)
        if pattern.search(filtered):
            filtered = pattern.sub("*" * len(word), filtered)
            was_filtered = True
    return filtered, was_filtered


def _get_chat_history(guild_id: str) -> list[dict]:
    with _chat_lock:
        dq = _chat_history.get(str(guild_id))
        return list(dq) if dq else []


def _append_chat_history(guild_id: str, message: dict) -> None:
    with _chat_lock:
        dq = _chat_history.setdefault(str(guild_id), deque(maxlen=CHAT_HISTORY_SIZE))
        dq.append(message)


def _get_chat_bridge_channel_id(guild_id: str) -> int | None:
    if guild_id == "world":
        return None
    try:
        raw = get_server_config(int(guild_id), CHAT_CHANNEL_CONFIG_KEY, None)
        return int(raw) if raw else None
    except (TypeError, ValueError):
        return None


def _make_chat_message(guild_id: str, user_id: str, name: str, text: str, *, source: str = "game", level: int | None = None) -> dict:
    return {
        "guild_id": str(guild_id),
        "user_id": str(user_id),
        "name": str(name),
        "text": str(text),
        "level": level,
        "source": source,  # "game" | "discord"
        "ts": int(time.time()),
    }


# --- 橋接頻道的權限 ---
# 能進 Explore 空間不代表能讀寫橋接的 Discord 頻道（例如管理員把聊天接到管理員限定的頻道，
# 或公開空間的訪客根本不是伺服器成員）。所以每個方向都用玩家本人在那個頻道的權限：
# Discord → 遊戲只送給看得到頻道的人、歷史只給能看頻道歷史的人、遊戲 → Discord 只收能在頻道發言的人。
# 查不到成員（訪客、不在快取）一律當作沒有權限：寧可不橋接，也不要洩漏。

def _get_chat_bridge_channel(guild_id: str):
    """這個伺服器的橋接頻道；沒設定、bot 看不到，或頻道不屬於這個伺服器時回傳 None。"""
    channel_id = _get_chat_bridge_channel_id(guild_id)
    if not channel_id:
        return None
    channel = bot.get_channel(channel_id)
    if channel is None or str(getattr(getattr(channel, "guild", None), "id", "")) != str(guild_id):
        return None
    return channel


def _bridge_rights(channel, user_id) -> tuple[bool, bool, bool]:
    """玩家在橋接頻道的權限：(看得到, 能發言, 能看歷史)。permissions_for 已經算進頻道覆寫與禁言（timeout）。"""
    guild = getattr(channel, "guild", None)
    try:
        member = guild.get_member(int(user_id)) if guild is not None else None
        if member is None:
            return False, False, False
        perms = channel.permissions_for(member)
    except Exception:
        return False, False, False
    can_view = bool(getattr(perms, "view_channel", False))
    return (
        can_view,
        can_view and bool(getattr(perms, "send_messages", False)),
        can_view and bool(getattr(perms, "read_message_history", False)),
    )


def _bridge_reader_sids(guild_id: str, channel) -> list[str]:
    """房間裡看得到橋接頻道的連線。"""
    with _session_lock:
        candidates = [
            (sid, sess.get("user_id"), sess.get("auth_token"))
            for sid, sess in socket_sessions.items()
            if str(sess.get("guild_id") or "") == str(guild_id)
        ]
    return [
        sid for sid, user_id, token in candidates
        if _auth_token_valid(token) and _bridge_rights(channel, user_id)[0]
    ]


def _visible_chat_history(guild_id: str, user_id) -> list[dict]:
    """加入房間時補發的歷史：從 Discord 來的訊息只給能看頻道歷史的人。"""
    history = _get_chat_history(guild_id)
    if any(message.get("source") == "discord" for message in history):
        channel = _get_chat_bridge_channel(guild_id)
        if channel is None or not _bridge_rights(channel, user_id)[2]:
            history = [message for message in history if message.get("source") != "discord"]
    return history


async def _forward_chat_to_discord(guild_id: str, name: str, text: str, user_id) -> None:
    """遊戲內訊息 → Discord 橋接頻道(過濾後的內容,防 mention)。只轉送能在頻道發言的玩家的訊息。"""
    channel = _get_chat_bridge_channel(guild_id)
    if channel is None or not _bridge_rights(channel, user_id)[1]:
        return
    try:
        await channel.send(
            f"🎮 **{name}**: {text}",
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except (discord.Forbidden, discord.HTTPException) as e:
        log(f"Chat bridge send failed for guild {guild_id}: {e}", level=logging.WARNING, module_name="Explore")


# --- Quests (one-time, server-side verified) ---

EXPLORE_QUESTS_KEY = "explore_quests"

# 一次性任務目錄。reward: 全域幣 / xp。requires: 前置任務 id 列表。
QUEST_CATALOG: dict[str, dict] = {
    "vill_rat": {
        "name": "explore.quest.vill_rat.name",
        "description": "explore.quest.vill_rat.desc",
        "reward_coins": 30,
        "reward_xp": 50,
        "requires": [],
    },
    "vill_delivery": {
        "name": "explore.quest.vill_delivery.name",
        "description": "explore.quest.vill_delivery.desc",
        "reward_coins": 30,
        "reward_xp": 50,
        "requires": [],
    },
    "vill_cabbage": {
        "name": "explore.quest.vill_cabbage.name",
        "description": "explore.quest.vill_cabbage.desc",
        "reward_coins": 30,
        "reward_xp": 50,
        "requires": [],
    },
    "vill_boss": {
        "name": "explore.quest.vill_boss.name",
        "description": "explore.quest.vill_boss.desc",
        "reward_coins": 200,
        "reward_xp": 300,
        "requires": ["vill_rat", "vill_delivery", "vill_cabbage"],
    },
    # 第二章「原曲不使用」：五個素材（打完第一章才能拿），湊齊之後首映會。
    **{
        quest_id: {
            "name": f"explore.quest.{quest_id}.name",
            "description": f"explore.quest.{quest_id}.desc",
            "reward_coins": 40,
            "reward_xp": 60,
            "requires": ["vill_boss"],
        }
        for quest_id in ("ch2_band", "ch2_temple", "ch2_number", "ch2_laugh", "ch2_cats")
    },
    "ch2_finale": {
        "name": "explore.quest.ch2_finale.name",
        "description": "explore.quest.ch2_finale.desc",
        "reward_coins": 250,
        "reward_xp": 350,
        "requires": ["ch2_band", "ch2_temple", "ch2_number", "ch2_laugh", "ch2_cats"],
    },
}


def _quest_name(quest: dict, *, locale: str | None = None) -> str:
    return t(quest["name"], locale=locale)


def _quest_description(quest: dict, *, locale: str | None = None) -> str:
    return t(quest["description"], locale=locale)


def _known_quests(raw) -> set[str]:
    if not isinstance(raw, list):
        return set()
    return {str(q) for q in raw if str(q) in QUEST_CATALOG}


def get_user_completed_quests(user_id: int) -> set[str]:
    return _known_quests(get_user_data(0, user_id, EXPLORE_QUESTS_KEY, []))


def _quest_prerequisites_met(quest_id: str, completed: set[str]) -> bool:
    quest = QUEST_CATALOG.get(quest_id)
    if not quest:
        return False
    return all(req in completed for req in quest.get("requires", []))


# Serializes "check ownership/completion -> move coins -> persist" for quests and skin purchases.
_reward_lock = threading.Lock()


def complete_user_quest(user_id: int, quest_id: str) -> tuple[bool, str | dict]:
    """
    Server-side one-time quest completion.
    Returns (True, result_dict) or (False, error_message).
    """
    quest_id = str(quest_id)
    quest = QUEST_CATALOG.get(quest_id)
    if not quest:
        return False, t("explore.err.unknown_quest")

    reward_coins = int(quest.get("reward_coins") or 0)
    reward_xp = int(quest.get("reward_xp") or 0)

    # One transaction for completion, coins and XP. No compensating payment if
    # one write fails, and concurrent chat/emote increments see the committed XP.
    coins_awarded = 0
    try:
        with _reward_lock, closing(db.get_connection()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            completed = _known_quests(read_user_value(conn, 0, user_id, EXPLORE_QUESTS_KEY, []))
            if quest_id in completed:
                return False, t("explore.err.quest_already_completed")
            if not _quest_prerequisites_met(quest_id, completed):
                return False, t("explore.err.quest_prerequisites_not_met")

            if reward_coins > 0 and _economy_available:
                paid, _before, _after = _economy_mod.mutate_balance_atomic(
                    _economy_mod.GLOBAL_GUILD_ID, user_id, reward_coins, connection=conn,
                )
                if not paid:
                    raise RuntimeError("Quest payout declined")
                coins_awarded = reward_coins
            completed.add(quest_id)
            write_user_value(conn, 0, user_id, EXPLORE_QUESTS_KEY, sorted(completed))
            xp, level, leveled_up = _add_xp_in(conn, user_id, reward_xp)
    except Exception as exc:
        log(f"Quest reward transaction failed: {type(exc).__name__}", level=logging.WARNING, module_name="Explore")
        return False, t("explore.err.quest_reward_failed")

    if coins_awarded:
        try:
            _economy_mod.log_transaction(
                _economy_mod.GLOBAL_GUILD_ID, user_id, 'explore_quest',
                reward_coins, getattr(_economy_mod, 'GLOBAL_CURRENCY_NAME', t('explore.value.global_currency_fallback')),
                f"完成 Explore 任務 {_quest_name(quest, locale='zh-TW')} ({quest_id})",  # i18n: skip (stored tx data)
            )
        except Exception as e:
            log(f"Quest transaction log failed for user {user_id}: {e}", level=logging.WARNING, module_name="Explore")

    return True, {
        "quest_id": str(quest_id),
        "name": _quest_name(quest),
        "coins": coins_awarded,
        "xp_gained": reward_xp,
        "xp": xp,
        "level": level,
        "leveled_up": leveled_up,
        "completed_quests": sorted(completed),
    }


def build_quest_state_payload(user_id: int) -> dict:
    completed = get_user_completed_quests(user_id)
    quests = []
    for qid, quest in QUEST_CATALOG.items():
        quests.append({
            "id": qid,
            "name": _quest_name(quest),
            "description": _quest_description(quest),
            "reward_coins": int(quest.get("reward_coins") or 0),
            "reward_xp": int(quest.get("reward_xp") or 0),
            "requires": list(quest.get("requires", [])),
            "completed": qid in completed,
            "available": _quest_prerequisites_met(qid, completed) and qid not in completed,
        })
    return {
        "quests": quests,
        "completed": sorted(completed),
        # 村莊 Boss 出現條件:三個小任務全完成
        "vill_boss_ready": _quest_prerequisites_met("vill_boss", completed),
        # 第二章首映會：五個素材都拿到了
        "ch2_finale_ready": _quest_prerequisites_met("ch2_finale", completed),
    }


def _normalize_save_id_allowlist(values) -> set[str]:
    allowed: set[str] = set()
    for value in values or ():
        try:
            value_int = int(value)
        except (TypeError, ValueError):
            continue
        if value_int > 0:
            allowed.add(str(value_int))
    return allowed


def _parse_optional_int(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _remove_user_from_space(guild_id: str | None, user_id: str | None) -> bool:
    """Drop player state only after the last session in this room has detached."""
    if not guild_id or not user_id:
        return False

    removed = False
    with _session_lock, _presence_lock:
        # A reconnect can overlap the previous socket, and the same user can
        # have another tab in this room. socket_sessions is authoritative.
        if any(sess.get("guild_id") == guild_id and str(sess.get("user_id")) == user_id
               for sess in socket_sessions.values()):
            return False
        presence = space_presence.get(guild_id)
        if presence and user_id in presence:
            presence.remove(user_id)
            removed = True
            if not presence:
                space_presence.pop(guild_id, None)

        players = space_players.get(guild_id)
        if players and user_id in players:
            del players[user_id]
            removed = True
            if not players:
                space_players.pop(guild_id, None)

    return removed


def _empty_explore_save_data() -> dict:
    return {
        "map_id": None,
        "x": None,
        "y": None,
        "guild_id": None,
        "is_world_map": None,
        "switches": {},
        "variables": {},
    }


def _sanitize_explore_save_entries(values, allowed_ids: set[str]) -> dict:
    if not isinstance(values, dict):
        return {}

    sanitized: dict = {}
    for raw_id, value in values.items():
        try:
            save_id = str(int(raw_id))
        except (TypeError, ValueError):
            continue
        if save_id not in allowed_ids:
            continue
        sanitized[save_id] = value
    return sanitized


def _sanitize_explore_save_data(payload, *, for_storage: bool) -> dict:
    payload = payload if isinstance(payload, dict) else {}
    sanitized = _empty_explore_save_data()

    allowed_switch_ids = _normalize_save_id_allowlist(EXPLORE_SAVE_ALLOWED_SWITCH_IDS)
    allowed_variable_ids = _normalize_save_id_allowlist(EXPLORE_SAVE_ALLOWED_VARIABLE_IDS)

    guild_id = payload.get("guild_id")
    if guild_id is not None:
        guild_id = str(guild_id).strip() or None

    raw_is_world_map = payload.get("is_world_map")
    if raw_is_world_map is None and guild_id is not None:
        is_world_map = guild_id == "world"
    elif raw_is_world_map is None:
        is_world_map = None
    else:
        is_world_map = bool(raw_is_world_map)

    sanitized.update({
        "map_id": _parse_optional_int(payload.get("map_id")),
        "x": _parse_optional_int(payload.get("x")),
        "y": _parse_optional_int(payload.get("y")),
        "guild_id": guild_id,
        "is_world_map": is_world_map,
        "switches": _sanitize_explore_save_entries(payload.get("switches"), allowed_switch_ids),
        "variables": _sanitize_explore_save_entries(payload.get("variables"), allowed_variable_ids),
    })

    updated_at = int(time.time()) if for_storage else _parse_optional_int(payload.get("updated_at"))
    if updated_at is not None:
        sanitized["updated_at"] = updated_at

    return sanitized


_save_data_lock = threading.Lock()


class SaveConflict(Exception):
    """A different client has already advanced this player's save."""


def get_explore_save_data(user_id: int) -> tuple[bool, dict]:
    stored = get_user_data(0, user_id, EXPLORE_SAVE_DATA_KEY, None)
    if not isinstance(stored, dict):
        return False, {**_empty_explore_save_data(), "revision": 0}
    data = _sanitize_explore_save_data(stored, for_storage=False)
    data["revision"] = _parse_optional_int(stored.get("revision")) or 0
    return True, data


def set_explore_save_data(user_id: int, payload) -> dict | None:
    sanitized = _sanitize_explore_save_data(payload, for_storage=True)
    # Flask processes requests on multiple threads. Only the server advances the
    # revision; older clients may still omit the precondition during rollout.
    with _save_data_lock:
        exists, previous = get_explore_save_data(user_id)
        if isinstance(payload, dict) and "expected_revision" in payload:
            if payload["expected_revision"] != previous["revision"]:
                # A retry after a lost HTTP response may already be durable.
                if exists and all(previous.get(k) == v for k, v in sanitized.items() if k != "updated_at"):
                    return previous
                raise SaveConflict
        sanitized["revision"] = previous["revision"] + 1
        if set_user_data(0, user_id, EXPLORE_SAVE_DATA_KEY, sanitized):
            return sanitized
        return None

def get_space_tiles(guild_id: int) -> list[dict]:
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT x, y, z, tile_id FROM explore_space_tiles WHERE guild_id = ?",
            (guild_id,),
        )
        rows = cursor.fetchall()
        return [
            {'x': int(r[0]), 'y': int(r[1]), 'z': int(r[2]), 'tile_id': r[3]}
            for r in rows
        ]


def set_space_tile(guild_id: int, x: int, y: int, z: int, tile_id: str):
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT OR REPLACE INTO explore_space_tiles (guild_id, x, y, z, tile_id) VALUES (?, ?, ?, ?, ?)",
            (guild_id, x, y, z, tile_id),
        )
        conn.commit()


# --- Space objects (furniture) ---
# 家具目錄放在遊戲端的 data/ExploreFurniture.json：畫圖用的欄位只有遊戲需要，
# 後端只讀 id 與佔地大小（fw×fh）來驗證擺放，兩邊不會各寫一份而對不上。

EXPLORE_FURNITURE_PATH = os.path.join(EXPLORE_GAME_DIR, "data", "ExploreFurniture.json")
EXPLORE_SPACE_MAP_PATH = os.path.join(EXPLORE_GAME_DIR, "data", "Map002.json")
SPACE_OBJECT_LIMIT = 60
SPACE_MEMBER_OBJECT_LIMIT = 5
# 出生點（11,11）與門（11,12）要空著，玩家才進得來、出得去。
SPACE_RESERVED_CELLS = frozenset({(11, 11), (11, 12)})
_SPACE_DEFAULT_SIZE = (23, 13)
_FURNITURE_MAX_FOOTPRINT = 6

_space_objects_lock = threading.Lock()
_furniture_catalog: dict[str, dict] | None = None
_space_map_size: tuple[int, int] | None = None


class SpaceObjectError(Exception):
    """擺放或移除被拒絕；code 會原樣傳給遊戲端顯示對應訊息。"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _load_furniture_catalog(path: str = EXPLORE_FURNITURE_PATH) -> dict[str, dict]:
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError) as exc:
        log(f"Explore furniture catalog unavailable: {exc}", level=logging.WARNING, module_name="Explore")
        return {}
    entries = raw.get("items") if isinstance(raw, dict) else None
    catalog: dict[str, dict] = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        item_id = str(entry.get("id") or "").strip()
        try:
            fw = int(entry.get("fw") or entry.get("w") or 1)
            fh = int(entry.get("fh") or entry.get("h") or 1)
            unlock = int(entry.get("unlock") or 0)
        except (TypeError, ValueError):
            continue  # 寫錯的 unlock 寧可整件不能用，也不要變成直接解鎖
        if not item_id or not (1 <= fw <= _FURNITURE_MAX_FOOTPRINT and 1 <= fh <= _FURNITURE_MAX_FOOTPRINT):
            continue
        catalog[item_id] = {
            "id": item_id,
            "fw": fw,
            "fh": fh,
            "seat": bool(entry.get("seat")),
            "board": bool(entry.get("board")),
            "unlock": max(0, unlock),  # 空間要累積幾小時才能擺；0 = 一開始就能擺
            "wall": bool(entry.get("wall")),  # 掛在牆上（牆面由遊戲判斷，和地板家具一樣不擋路的檢查在遊戲端）
            "emoji": bool(entry.get("emoji")),  # 掛畫：擺的時候要選一個伺服器的表情符號
            # 貼圖海報：擺的時候要選一個伺服器的貼圖（和 emoji 同時寫的話算掛畫）
            "sticker": bool(entry.get("sticker")) and not bool(entry.get("emoji")),
            "voice": bool(entry.get("voice")),  # 語音看板：顯示誰在這個伺服器的語音頻道
            "music": bool(entry.get("music")),  # 自動風琴：顯示 Yee 在這個伺服器播的歌
            # 紀念品：要先持有（explore_inventory）才能擺，每人在同一個空間只能擺一件；不看共同成長的解鎖
            "souvenir": bool(entry.get("souvenir")),
        }
        if catalog[item_id]["souvenir"]:
            catalog[item_id]["unlock"] = 0
    return catalog


def _get_furniture_catalog() -> dict[str, dict]:
    global _furniture_catalog
    if _furniture_catalog is None:
        _furniture_catalog = _load_furniture_catalog()
    return _furniture_catalog


def _get_space_map_size() -> tuple[int, int]:
    global _space_map_size
    if _space_map_size is None:
        try:
            with open(EXPLORE_SPACE_MAP_PATH, encoding="utf-8") as fh:
                data = json.load(fh)
            _space_map_size = (int(data["width"]), int(data["height"]))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log(f"Explore space map size unavailable, using default: {exc}", level=logging.WARNING, module_name="Explore")
            _space_map_size = _SPACE_DEFAULT_SIZE
    return _space_map_size


# --- 個人房間 ---
# 每個人一間，格局和伺服器空間一樣（Map002）。房間編號是 "u<使用者 id>"：伺服器空間是純數字的伺服器 id、
# 大廳是 "world"，三種不會撞在一起。資料表沿用 space_key（伺服器空間 guild:<id>，個人房間 user:<id>）。
#
# 誰能進：房間主人，以及和主人在同一個 Discord Activity（同一個 instance）裡的人。
# 「在同一個 Activity」不信用戶端自己報的 instance_id：登入時用 bot token 向 Discord 查這個 instance 現在有誰，
# 本人在名單裡才記進 explore_activity_members。之後進房間只查這張表，不再打 Discord。
# 在私訊、群組私訊或沒有 Explore 的伺服器開啟時，大家落在這個 Activity 第一個登入的人（房東）的房間。
#
# 只有主人能佈置：一開始就有的家具和自己的紀念品。跟伺服器綁在一起的東西不進個人房間：
# 共同成長解鎖的家具、掛畫與海報（伺服器的表情符號與貼圖）、語音看板、自動風琴；
# 也沒有吉祥物、共同成長、最近來過的人、狀態訊息、公開目錄，聊天與留言不轉到 Discord。
# 留言簿可以擺：進得來的人都能留言，主人可以收掉任何一則。

HOME_ROOM_PREFIX = "u"
HOME_EXCLUDED_FLAGS = ("emoji", "sticker", "voice", "music")  # 跟伺服器綁在一起的家具
ACTIVITY_MEMBER_KEEP_SECONDS = 2 * 24 * 3600
ACTIVITY_HOME_LIST_LIMIT = 25
# 剛開啟時 Discord 的名單可能還沒有自己：不在名單上時隔一下再查一次
ACTIVITY_VERIFY_RETRY_SECONDS = 1.0
_ACTIVITY_INSTANCE_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,200}")
_activity_lock = threading.Lock()
_NOT_FETCHED = object()


def home_room_id(user_id) -> str:
    return f"{HOME_ROOM_PREFIX}{int(user_id)}"


def home_owner_id(room) -> str | None:
    """個人房間的主人（使用者 id 字串）；不是個人房間時回傳 None。"""
    text = str(room or "")
    digits = text[len(HOME_ROOM_PREFIX):]
    if text.startswith(HOME_ROOM_PREFIX) and digits.isascii() and digits.isdigit():
        return str(int(digits))
    return None


def is_home_room(room) -> bool:
    return home_owner_id(room) is not None


def home_allows_item(item: dict) -> bool:
    """個人房間能擺的家具：不用等共同成長解鎖、也不跟伺服器綁在一起（紀念品另外看有沒有拿到）。"""
    if item.get("souvenir"):
        return True
    return not item.get("unlock") and not any(item.get(flag) for flag in HOME_EXCLUDED_FLAGS)


def valid_activity_instance_id(instance_id) -> bool:
    return isinstance(instance_id, str) and bool(_ACTIVITY_INSTANCE_ID_RE.fullmatch(instance_id))


def _fetch_activity_instance(instance_id: str) -> dict | None:
    """向 Discord 查這個 Activity instance（bot token）。不存在、查不到或格式不對時回傳 None。"""
    app_id = getattr(bot, "application_id", None)
    if not app_id or not valid_activity_instance_id(instance_id):
        return None
    try:
        response = requests.get(
            f"https://discord.com/api/v10/applications/{int(app_id)}/activity-instances/{instance_id}",
            headers={"Authorization": f"Bot {config('TOKEN')}"},
            timeout=5,
        )
    except requests.RequestException as exc:
        log(f"Activity instance lookup failed: {exc}", level=logging.WARNING, module_name="Explore")
        return None
    if response.status_code != 200:
        return None
    try:
        data = response.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _activity_from_instance(data, instance_id: str, user_id) -> dict | None:
    """Discord 回傳的 instance 裡有這個人時，回傳 {"instance_id", "kind", "guild_id"}。"""
    if not isinstance(data, dict):
        return None
    users = {str(u.get("id") if isinstance(u, dict) else u) for u in (data.get("users") or [])}
    if str(user_id) not in users:
        return None
    location = data.get("location") if isinstance(data.get("location"), dict) else {}
    kind = location.get("kind") if location.get("kind") in ("gc", "pc") else None
    guild_id = str(location.get("guild_id") or "")
    return {"instance_id": instance_id, "kind": kind, "guild_id": guild_id if guild_id.isdigit() else None}


def verify_activity_instance(instance_id, user_id, prefetched=_NOT_FETCHED) -> dict | None:
    """
    登入的人現在真的在這個 Activity 裡時回傳 {"instance_id", "kind", "guild_id"}，否則 None。
    prefetched：登入時和其他 Discord 查詢同時查好的結果（那時還不知道是誰，只能先查）。
    """
    if not valid_activity_instance_id(instance_id):
        return None
    data = _fetch_activity_instance(instance_id) if prefetched is _NOT_FETCHED else prefetched
    activity = _activity_from_instance(data, instance_id, user_id)
    if activity is None and data is not None:
        time.sleep(ACTIVITY_VERIFY_RETRY_SECONDS)
        activity = _activity_from_instance(_fetch_activity_instance(instance_id), instance_id, user_id)
    return activity


def record_activity_member(instance_id: str, user_id, name, now: float | None = None) -> None:
    """記下這個人在這個 Activity 裡登入過；第一次記的時間不變（房東看這個）。順便清掉過期的紀錄。"""
    now = time.time() if now is None else now
    with _activity_lock, db.get_connection() as conn:
        conn.execute("DELETE FROM explore_activity_members WHERE seen_at < ?", (now - ACTIVITY_MEMBER_KEEP_SECONDS,))
        conn.execute(
            "INSERT OR IGNORE INTO explore_activity_members (instance_id, user_id, name, joined_at, seen_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (str(instance_id), int(user_id), name, now, now),
        )
        conn.execute(
            "UPDATE explore_activity_members SET name = ?, seen_at = ? WHERE instance_id = ? AND user_id = ?",
            (name, now, str(instance_id), int(user_id)),
        )
        conn.commit()


def get_activity_members(instance_id, now: float | None = None) -> list[dict]:
    """這個 Activity 裡登入過的人 [{"user_id", "name"}]，先來的在前面（第一個是房東）。"""
    if not instance_id:
        return []
    now = time.time() if now is None else now
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT user_id, name FROM explore_activity_members WHERE instance_id = ? AND seen_at >= ?"
            " ORDER BY joined_at, user_id",
            (str(instance_id), now - ACTIVITY_MEMBER_KEEP_SECONDS),
        ).fetchall()
    return [{"user_id": str(row[0]), "name": row[1] or ""} for row in rows]


def can_enter_home(owner_id, user_id, instance_id, now: float | None = None) -> bool:
    """主人自己；或兩個人都在同一個 Activity 裡登入過（instance_id 是這個人登入時驗證過的那個）。"""
    if str(owner_id) == str(user_id):
        return True
    if not instance_id:
        return False
    members = {member["user_id"] for member in get_activity_members(instance_id, now)}
    return str(owner_id) in members and str(user_id) in members


def home_owner_name(owner_id) -> str | None:
    """門牌上的名字：還有效的登入或 Activity 紀錄裡的名字；都沒有時用 bot 看得到的名字。"""
    uid = str(owner_id)
    with _auth_lock:
        for entry in auth_tokens.values():
            if str(entry.get("user_id")) == uid and entry.get("username"):
                return str(entry["username"])
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT name FROM explore_activity_members WHERE user_id = ? AND name IS NOT NULL ORDER BY seen_at DESC LIMIT 1",
            (int(uid),),
        ).fetchone()
    if row and row[0]:
        return str(row[0])
    user = bot.get_user(int(uid))
    return getattr(user, "name", None) if user is not None else None


def _launch_guild_ready(guild_id) -> bool:
    """從這個伺服器開啟時能不能直接落在它的空間：bot 在裡面，而且開著 Explore。"""
    gid = str(guild_id or "")
    if not gid.isdigit():
        return False
    try:
        server = get_explore_server(int(gid))
    except Exception:
        return False
    return bool(server and server.get("enabled")) and bot.get_guild(int(gid)) is not None


def decide_landing(user_id, username, launch_guild_id, activity) -> dict:
    """
    開啟 Activity 後先去哪裡。從有 Explore 的伺服器開啟：那個伺服器的空間（和以前一樣）。
    其他地方（私訊、群組私訊、沒有 Explore 的伺服器）：這個 Activity 房東的房間；確認不了 Activity 時是自己的房間。
    """
    guild_id = activity["guild_id"] if activity else launch_guild_id
    if guild_id and _launch_guild_ready(guild_id):
        return {"kind": "guild", "room": str(guild_id)}
    members = get_activity_members(activity["instance_id"]) if activity else []
    host = members[0] if members else {"user_id": str(int(user_id)), "name": username}
    return {
        "kind": "home",
        "room": home_room_id(host["user_id"]),
        "owner": {"id": host["user_id"], "name": host["name"] or None},
    }


def _space_is_admin(space_id, user_id) -> bool:
    """能收掉空間裡任何東西（家具、留言）的人：伺服器空間是管理員，個人房間是主人。"""
    owner = home_owner_id(space_id)
    if owner is not None:
        return str(user_id) == owner
    return _is_explore_guild_admin(space_id, user_id)


def _space_key(guild_id) -> str:
    owner = home_owner_id(guild_id)
    if owner is not None:
        return f"user:{owner}"
    return f"guild:{int(guild_id)}"


def _object_cells(item: dict, x: int, y: int) -> set[tuple[int, int]]:
    return {(x + dx, y + dy) for dx in range(item["fw"]) for dy in range(item["fh"])}


def _seat_cells(item: dict, x: int, y: int) -> set[tuple[int, int]]:
    """可以坐的格子：有 seat 的家具，佔地的最下排每一格都能坐一個人。"""
    if not item.get("seat"):
        return set()
    bottom = y + item["fh"] - 1
    return {(x + dx, bottom) for dx in range(item["fw"])}


def find_space_seat(guild_id, x: int, y: int) -> dict | None:
    catalog = _get_furniture_catalog()
    for obj in get_space_objects(guild_id):
        if (x, y) in _seat_cells(catalog[obj["item_id"]], obj["x"], obj["y"]):
            return obj
    return None


def _object_payload(object_id, item_id, x, y, variant, placed_by, data) -> dict:
    payload = {"id": int(object_id), "item_id": item_id, "x": int(x), "y": int(y), "variant": int(variant), "placed_by": str(placed_by)}
    for kind in ("emoji", "sticker"):
        art = _object_art(data, kind)
        if art:
            payload[kind] = art
    return payload


def _object_art(data, kind: str) -> dict | None:
    """
    掛畫的表情符號或海報的貼圖 {"id", "name"}（資料庫裡的 JSON，鍵是 <kind>_id／<kind>_name）；
    沒有或壞掉時回傳 None。
    """
    if not data:
        return None
    try:
        parsed = json.loads(data) if isinstance(data, str) else data
        art_id = str(parsed[f"{kind}_id"])
    except (TypeError, ValueError, KeyError):
        return None
    if not art_id.isdigit():
        return None
    limit = STICKER_NAME_MAX if kind == "sticker" else EMOJI_NAME_MAX
    return {"id": art_id, "name": str(parsed.get(f"{kind}_name") or "")[:limit]}


def _object_emoji(data) -> dict | None:
    return _object_art(data, "emoji")


def get_space_objects(guild_id) -> list[dict]:
    """空間裡的物件；目錄裡已經沒有的物品不回傳，也不佔位置。"""
    catalog = _get_furniture_catalog()
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT id, item_id, x, y, variant, placed_by, data FROM explore_space_objects WHERE space_key = ? ORDER BY id",
            (_space_key(guild_id),),
        ).fetchall()
    return [_object_payload(*r) for r in rows if r[1] in catalog]


def place_space_object(
    guild_id, user_id, item_id: str, x: int, y: int, *, is_admin: bool,
    emoji: dict | None = None, sticker: dict | None = None,
) -> dict:
    """
    驗證後存檔並回傳新物件；不符合時丟出 SpaceObjectError。權限由呼叫端判斷。
    掛畫（目錄 emoji: true）一定要有 emoji {"id", "name"}，呼叫端要先確認它是這個伺服器能用的表情符號；
    貼圖海報（sticker: true）一樣要有 sticker {"id", "name"}。
    """
    catalog = _get_furniture_catalog()
    item = catalog.get(str(item_id))
    if not item:
        raise SpaceObjectError("unknown_item")
    if is_home_room(guild_id) and not home_allows_item(item):
        raise SpaceObjectError("guild_only")
    data = None
    if item.get("emoji"):
        if not emoji or not str(emoji.get("id") or "").isdigit():
            raise SpaceObjectError("unknown_emoji")
        data = json.dumps({"emoji_id": str(emoji["id"]), "emoji_name": str(emoji.get("name") or "")[:EMOJI_NAME_MAX]})
    elif item.get("sticker"):
        if not sticker or not str(sticker.get("id") or "").isdigit():
            raise SpaceObjectError("unknown_sticker")
        data = json.dumps({"sticker_id": str(sticker["id"]), "sticker_name": str(sticker.get("name") or "")[:STICKER_NAME_MAX]})
    width, height = _get_space_map_size()
    cells = _object_cells(item, x, y)
    if any(not (0 <= cx < width and 0 <= cy < height) for cx, cy in cells):
        raise SpaceObjectError("out_of_bounds")
    if cells & SPACE_RESERVED_CELLS:
        raise SpaceObjectError("reserved")
    # 管理員也一樣：解鎖靠大家一起待的時間，不靠權限
    if item.get("unlock") and get_space_growth_minutes(guild_id) < item["unlock"] * 60:
        raise SpaceObjectError("locked")
    # 紀念品是個人的：管理員也要自己拿到才能擺
    if item.get("souvenir") and not has_souvenir(user_id, item["id"]):
        raise SpaceObjectError("not_owned")

    with _space_objects_lock:
        existing = get_space_objects(guild_id)
        if len(existing) >= SPACE_OBJECT_LIMIT:
            raise SpaceObjectError("space_full")
        if not is_admin and sum(1 for o in existing if o["placed_by"] == str(user_id)) >= SPACE_MEMBER_OBJECT_LIMIT:
            raise SpaceObjectError("member_limit")
        if item.get("souvenir") and any(
            o["item_id"] == item["id"] and o["placed_by"] == str(user_id) for o in existing
        ):
            raise SpaceObjectError("souvenir_placed")
        for other in existing:
            if cells & _object_cells(catalog[other["item_id"]], other["x"], other["y"]):
                raise SpaceObjectError("occupied")
        with db.get_connection() as conn:
            cursor = conn.execute(
                "INSERT INTO explore_space_objects (space_key, item_id, x, y, variant, placed_by, data) VALUES (?, ?, ?, ?, 0, ?, ?)",
                (_space_key(guild_id), item["id"], x, y, int(user_id), data),
            )
            conn.commit()
            object_id = int(cursor.lastrowid)
    return _object_payload(object_id, item["id"], x, y, 0, user_id, data)


def move_space_object(guild_id, user_id, object_id: int, x: int, y: int, *, is_admin: bool) -> tuple[dict, dict]:
    """
    把物件移到 (x, y)，回傳 (移動前, 移動後)。規則和擺放一樣，只是不算自己原本佔的格子；
    管理員可以移動任何物件，其他人只能移動自己放的。權限（能不能佈置）由呼叫端判斷。
    """
    catalog = _get_furniture_catalog()
    width, height = _get_space_map_size()
    with _space_objects_lock:
        existing = get_space_objects(guild_id)
        current = next((o for o in existing if o["id"] == int(object_id)), None)
        if current is None:
            raise SpaceObjectError("not_found")
        if not is_admin and current["placed_by"] != str(user_id):
            raise SpaceObjectError("not_owner")
        item = catalog[current["item_id"]]
        cells = _object_cells(item, x, y)
        if any(not (0 <= cx < width and 0 <= cy < height) for cx, cy in cells):
            raise SpaceObjectError("out_of_bounds")
        if cells & SPACE_RESERVED_CELLS:
            raise SpaceObjectError("reserved")
        for other in existing:
            if other["id"] != current["id"] and cells & _object_cells(catalog[other["item_id"]], other["x"], other["y"]):
                raise SpaceObjectError("occupied")
        with db.get_connection() as conn:
            conn.execute("UPDATE explore_space_objects SET x = ?, y = ? WHERE id = ?", (int(x), int(y), current["id"]))
            conn.commit()
    return current, {**current, "x": int(x), "y": int(y)}


def remove_space_object(guild_id, user_id, object_id: int, *, is_admin: bool) -> dict:
    """管理員可以移除任何物件，其他人只能移除自己放的。回傳被移除的物件。"""
    with _space_objects_lock:
        with db.get_connection() as conn:
            row = conn.execute(
                "SELECT placed_by, item_id, x, y FROM explore_space_objects WHERE id = ? AND space_key = ?",
                (int(object_id), _space_key(guild_id)),
            ).fetchone()
            if not row:
                raise SpaceObjectError("not_found")
            if not is_admin and str(row[0]) != str(user_id):
                raise SpaceObjectError("not_owner")
            conn.execute("DELETE FROM explore_space_objects WHERE id = ?", (int(object_id),))
            conn.commit()
    return {"id": int(object_id), "item_id": row[1], "x": int(row[2]), "y": int(row[3]), "placed_by": str(row[0])}


def _space_decor_access(guild_id, user_id, guild_ids, server: dict) -> tuple[bool, bool]:
    """回傳 (能不能佈置, 是不是管理員)。成員要在管理員開放後才能佈置；個人房間只有主人能佈置。"""
    owner = home_owner_id(guild_id)
    if owner is not None:
        return str(user_id) == owner, str(user_id) == owner
    if _is_explore_guild_admin(guild_id, user_id):
        return True, True
    allowed = bool(server.get("member_decor")) and _is_explore_server_member(guild_id, guild_ids)
    return allowed, False


def _build_space_decor_payload(guild_id, user_id, guild_ids, server: dict) -> dict:
    can_decorate, is_admin = _space_decor_access(guild_id, user_id, guild_ids, server)
    return {
        "member_decor": bool(server.get("member_decor")),
        "is_member": _is_explore_server_member(guild_id, guild_ids),
        "can_decorate": can_decorate,
        "can_manage": is_admin,
        "space_limit": SPACE_OBJECT_LIMIT,
        "member_limit": SPACE_MEMBER_OBJECT_LIMIT,
        "voice_board": bool(server.get("voice_board", True)),
        # 自己有哪些紀念品：沒有佈置權限的人也拿得到（成長卡片裡看收藏與取得方式）
        "souvenirs": get_user_souvenirs(user_id),
    }


# --- 留言簿 ---
# 聊天是「當下的對話」：只在記憶體、雙向橋接 Discord、有聊天 XP。
# 留言是「留下來的東西」：存在資料庫、跟著空間（不跟著某件家具）、不給 XP；
# 新留言單向轉貼到同一個橋接頻道，遊戲裡刪掉時連同 Discord 上的那則一起刪。

NOTE_MAX_LENGTH = 140
NOTE_VISIBLE = 30
NOTE_PER_USER = 3  # 每人在同一個空間最多同時留幾則；不自動刪舊的，要自己收掉
NOTE_COOLDOWN_SECONDS = 30.0

_notes_lock = threading.Lock()
# user_id(str) -> 上次留言時間（只在記憶體，重啟後歸零）
_note_last_posted: dict[str, float] = {}


def space_has_board(guild_id) -> bool:
    catalog = _get_furniture_catalog()
    return any(catalog[o["item_id"]].get("board") for o in get_space_objects(guild_id))


def get_space_notes(guild_id, limit: int = NOTE_VISIBLE, *, viewer_id=None) -> list[dict]:
    """最新留言加上仍占本人配額的舊留言（最多再三則），同一則只回傳一次。"""
    key = _space_key(guild_id)
    with closing(db.get_connection()) as conn:
        rows = conn.execute(
            """WITH latest AS (
                   SELECT id, user_id, name, text, created_at FROM explore_space_notes
                   WHERE space_key = ? ORDER BY id DESC LIMIT ?
               )
               SELECT * FROM latest
               UNION
               SELECT id, user_id, name, text, created_at FROM explore_space_notes
               WHERE space_key = ? AND user_id = ?
               ORDER BY id DESC""",
            (key, int(limit), key, int(viewer_id) if viewer_id is not None else None),
        ).fetchall()
    return [
        {"id": int(r[0]), "user_id": str(r[1]), "name": r[2], "text": r[3], "ts": int(r[4])}
        for r in reversed(rows)
    ]


def post_space_note(guild_id, user_id, name: str, text: str, *, now: float | None = None) -> dict:
    """過濾禁字後存一則留言並回傳；權限（成員）由呼叫端判斷，不符合時丟出 SpaceObjectError。"""
    text = str(text or "").strip()[:NOTE_MAX_LENGTH]
    if not text:
        raise SpaceObjectError("empty")
    if not space_has_board(guild_id):
        raise SpaceObjectError("no_board")
    text, _was_filtered = filter_chat_text(text, "world" if is_home_room(guild_id) else str(int(guild_id)))
    uid = str(int(user_id))
    name = str(name or "")[:64]
    now = time.time() if now is None else float(now)
    with _notes_lock:
        if now - _note_last_posted.get(uid, float("-inf")) < NOTE_COOLDOWN_SECONDS:
            raise SpaceObjectError("too_fast")
        with db.get_connection() as conn:
            (count,) = conn.execute(
                "SELECT COUNT(*) FROM explore_space_notes WHERE space_key = ? AND user_id = ?",
                (_space_key(guild_id), int(uid)),
            ).fetchone()
            if count >= NOTE_PER_USER:
                raise SpaceObjectError("note_limit")
            cursor = conn.execute(
                "INSERT INTO explore_space_notes (space_key, user_id, name, text, created_at) VALUES (?, ?, ?, ?, ?)",
                (_space_key(guild_id), int(uid), name, text, int(now)),
            )
            conn.commit()
            note_id = int(cursor.lastrowid)
        _note_last_posted[uid] = now
    return {"id": note_id, "user_id": uid, "name": name, "text": text, "ts": int(now)}


def remove_space_note(guild_id, user_id, note_id: int, *, is_admin: bool) -> dict:
    """管理員可以刪任何留言，其他人只能刪自己的。回傳被刪的留言與它在 Discord 的轉貼位置。"""
    with _notes_lock:
        with db.get_connection() as conn:
            row = conn.execute(
                "SELECT user_id, discord_channel_id, discord_message_id FROM explore_space_notes "
                "WHERE id = ? AND space_key = ?",
                (int(note_id), _space_key(guild_id)),
            ).fetchone()
            if not row:
                raise SpaceObjectError("not_found")
            if not is_admin and str(row[0]) != str(user_id):
                raise SpaceObjectError("not_owner")
            conn.execute("DELETE FROM explore_space_notes WHERE id = ?", (int(note_id),))
            conn.commit()
    return {"id": int(note_id), "user_id": str(row[0]), "discord_channel_id": row[1], "discord_message_id": row[2]}


def _set_note_discord_copy(note_id: int, channel_id: int, message_id: int) -> bool:
    """記下轉貼位置。回傳 False 代表留言在轉貼途中被刪了，呼叫端要把剛貼出去的那則刪掉。"""
    with _notes_lock:
        with db.get_connection() as conn:
            cursor = conn.execute(
                "UPDATE explore_space_notes SET discord_channel_id = ?, discord_message_id = ? WHERE id = ?",
                (int(channel_id), int(message_id), int(note_id)),
            )
            conn.commit()
            return cursor.rowcount > 0


def _build_space_board_payload(guild_id, user_id, guild_ids) -> dict:
    home = is_home_room(guild_id)
    is_admin = _space_is_admin(guild_id, user_id)
    return {
        # 個人房間：進得來的人都能留言（進房間時已經檢查過）
        "can_post": home or is_admin or _is_explore_server_member(guild_id, guild_ids),
        "can_manage": is_admin,
        "per_user": NOTE_PER_USER,
        "max_length": NOTE_MAX_LENGTH,
        "cooldown": int(NOTE_COOLDOWN_SECONDS),
        # 讓遊戲告訴玩家：新留言也會貼到 Discord（只有能在橋接頻道發言的人的留言會貼過去）
        "bridged": not home and _note_bridge_allowed(str(guild_id), user_id),
    }


# --- 共同成長 ---
# 大家在空間裡一起活動的時間（人×分鐘）累積起來，解鎖目錄裡 unlock > 0 的家具。
# 資料庫只存每個空間的總分鐘數；誰最近有沒有活動只在記憶體裡判斷，不寫進資料庫。
# 這是遊戲狀態，和 explore_metrics 的匿名每日彙總分開。分鐘數只會增加，
# 所以已經擺好的家具不受影響；XP 與經濟系統完全不碰。

GROWTH_TICK_SECONDS = 60  # 每一輪替每位有在活動的玩家加一分鐘
# 超過這麼久沒有移動、聊天、表情、坐下、留言或佈置，就不算在「一起待著」；
# 但坐在座位上、而且空間裡還有別人時照算（用語音聊天時常常整段時間都不按鍵）。
GROWTH_IDLE_SECONDS = 30 * 60

_growth_lock = threading.Lock()
_background_tasks_started = False


def get_space_growth_minutes(guild_id) -> int:
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT minutes FROM explore_space_growth WHERE space_key = ?", (_space_key(guild_id),)
        ).fetchone()
    return int(row[0]) if row else 0


def add_space_growth(increments: dict) -> dict[str, tuple[int, int]]:
    """把每個空間這一輪的分鐘數加上去，回傳 {guild_id: (加之前, 加之後)}。"""
    results: dict[str, tuple[int, int]] = {}
    with _growth_lock:
        with db.get_connection() as conn:
            for guild_id, minutes in increments.items():
                minutes = int(minutes)
                if minutes <= 0:
                    continue
                key = _space_key(guild_id)
                row = conn.execute("SELECT minutes FROM explore_space_growth WHERE space_key = ?", (key,)).fetchone()
                before = int(row[0]) if row else 0
                conn.execute(
                    "INSERT OR REPLACE INTO explore_space_growth (space_key, minutes) VALUES (?, ?)",
                    (key, before + minutes),
                )
                results[str(guild_id)] = (before, before + minutes)
            conn.commit()
    return results


def _growth_unlocks_between(before: int, after: int) -> list[str]:
    """分鐘數從 before 變成 after 時，剛好跨過門檻而解鎖的家具。"""
    return [
        item["id"]
        for item in _get_furniture_catalog().values()
        if item.get("unlock") and before < item["unlock"] * 60 <= after
    ]


def _build_space_growth_payload(guild_id) -> dict:
    # 門檻寫在遊戲端的目錄裡（unlock），這裡只給目前的總量
    return {"minutes": get_space_growth_minutes(guild_id)}


def _mark_space_active(guild_id, user_id, now: float | None = None) -> None:
    """玩家在空間裡做了事：記下時間，用來判斷有沒有閒置。"""
    if not guild_id or not user_id:
        return
    with _presence_lock:
        player = (space_players.get(str(guild_id)) or {}).get(str(user_id))
        if player is not None:
            player["active_at"] = time.time() if now is None else now


def _active_space_members(now: float) -> dict[str, list[str]]:
    """每個空間這一輪算在「一起待著」的人（user id）。大廳（world）不算。"""
    members: dict[str, list[str]] = {}
    with _presence_lock:
        for guild_id, players in space_players.items():
            if not str(guild_id).isdigit():
                continue
            together = len(players) >= 2
            active = [
                str(uid)
                for uid, player in players.items()
                if now - float(player.get("active_at") or 0) <= GROWTH_IDLE_SECONDS
                or (together and player.get("seat"))
            ]
            if active:
                members[str(guild_id)] = active
    return members


def _active_space_counts(now: float) -> dict[str, int]:
    """每個空間這一輪有幾個人算在「一起待著」。"""
    return {guild_id: len(uids) for guild_id, uids in _active_space_members(now).items()}


async def _growth_tick(now: float | None = None) -> None:
    """一輪計時：加上分鐘數，並告訴房間裡的人目前的總量與剛解鎖的家具。"""
    members = _active_space_members(time.time() if now is None else now)
    if not members:
        return
    # 季節活動：這一輪有人陪著的空間，裡面算在「一起待著」的人都拿到那一季的紀念品（已經有的什麼都不做）。
    # 有拜年的活動改成拜年拿（on_season_greet），這裡不給。
    season = current_season(now)
    if season and season.get("souvenir") and not season.get("greet"):
        for uids in members.values():
            if len(uids) >= SEASON_TOGETHER:
                for uid in uids:
                    await _award_souvenir(uid, season["souvenir"])
    results = await asyncio.to_thread(add_space_growth, {guild_id: len(uids) for guild_id, uids in members.items()})
    for guild_id, (before, after) in results.items():
        await sio.emit(
            "space_growth",
            {"guild_id": guild_id, "minutes": after, "unlocked": _growth_unlocks_between(before, after)},
            room=guild_id,
        )
        # 吉祥物在這一輪升級：這一輪算在裡面的人拿到慶祝櫻桃派（藏起來的吉祥物沒有人看到牠長大，不算）
        if mascot_level(after) > mascot_level(before) and not await asyncio.to_thread(is_space_mascot_hidden, guild_id):
            for uid in members.get(guild_id, ()):
                await _award_souvenir(uid, SOUVENIR_PARTY)


async def _growth_loop() -> None:
    """每分鐘一次：共同成長計時，順便重新檢查所有連線（token 到期、漏掉的權限變更）。"""
    while True:
        await sio.sleep(GROWTH_TICK_SECONDS)
        try:
            await _growth_tick()
        except Exception as exc:
            log(f"Explore growth tick failed: {exc}", level=logging.WARNING, module_name="Explore")
        try:
            await _revalidate_space_sockets()
        except Exception as exc:
            log(f"Explore access check failed: {exc}", level=logging.WARNING, module_name="Explore")
        try:
            await asyncio.to_thread(_maybe_prune_season_greetings)
        except Exception as exc:
            log(f"Explore greeting cleanup failed: {exc}", level=logging.WARNING, module_name="Explore")


def _ensure_background_tasks() -> None:
    """第一位玩家連上來時才開始計時（共同成長、自動風琴、語音看板）；那時伺服器的事件迴圈一定在跑。"""
    global _background_tasks_started
    if _background_tasks_started:
        return
    _background_tasks_started = True
    sio.start_background_task(_growth_loop)
    sio.start_background_task(_space_music_loop)
    sio.start_background_task(_space_voice_loop)


# --- 最近來過的人（門牌卡片） ---
# 讓沒人在線時房間也不是空的。每人每個空間只留一筆（最後一次的時間），超過 7 天就刪。
# 只有伺服器成員看得到名單；其他伺服器來的訪客只算人數，不存名字。
# 玩家可以選擇不被列出（VISIT_HIDE_KEY），選了就刪掉他在所有空間的紀錄，之後也不再記。
# 這是遊戲功能，和 explore_metrics 的匿名每日彙總分開。

VISIT_KEEP_SECONDS = 7 * 24 * 3600
VISIT_LIST_LIMIT = 12
VISIT_NAME_MAX = 64
VISIT_HIDE_KEY = "explore_hide_visits"


def _snapshot_space_visitors(now: float | None = None) -> str:
    now = time.time() if now is None else float(now)
    with closing(db.get_connection()) as conn:
        return explore_metrics.record_visitor_snapshot(_metrics, conn, now, VISIT_KEEP_SECONDS)


async def _visitor_snapshot_loop() -> None:
    """bot 就緒即取快照，不必等玩家上線。跨日或寫入失敗時，下一分鐘再試。"""
    recorded_day = None
    while True:
        try:
            if recorded_day != explore_metrics.today_key():
                recorded_day = await asyncio.to_thread(_snapshot_space_visitors)
        except Exception as exc:
            log(f"Explore visitor snapshot failed: {type(exc).__name__}", level=logging.WARNING, module_name="Explore")
        await asyncio.sleep(60)


def is_visits_hidden(user_id) -> bool:
    try:
        return bool(get_user_data(0, int(user_id), VISIT_HIDE_KEY, False))
    except (TypeError, ValueError):
        return True


def _visits_hidden_in(conn, user_id: int) -> bool:
    # Older data may use Python's "False" rather than JSON's "false".
    value = read_user_value(conn, 0, user_id, VISIT_HIDE_KEY, False)
    return value != "False" and bool(value)


def set_visits_hidden(user_id, hidden: bool) -> bool:
    """不被列出：記下設定，並刪掉這個人在所有空間的到訪紀錄。"""
    uid = int(user_id)
    with closing(db.get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        write_user_value(conn, 0, uid, VISIT_HIDE_KEY, json.dumps(bool(hidden)))
        if hidden:
            conn.execute("DELETE FROM explore_space_visits WHERE user_id = ?", (str(uid),))
            # 摸過吉祥物的紀錄留著（次數照算），只是不再有名字
            conn.execute("UPDATE explore_mascot_pets SET name = NULL WHERE user_id = ?", (str(uid),))
    return bool(hidden)


def record_space_visit(guild_id, user_id, name, is_member: bool, now: float | None = None) -> bool:
    """進入伺服器空間時記一筆（同一個人同一個空間只留最後一次），順便刪掉過期的。大廳不記。"""
    if not str(guild_id).isdigit() or not str(user_id).isdigit():
        return False
    now = time.time() if now is None else float(now)
    key = _space_key(guild_id)
    stored_name = str(name or "")[:VISIT_NAME_MAX] if is_member else None
    with closing(db.get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if _visits_hidden_in(conn, int(user_id)):
            return False
        conn.execute(
            "INSERT OR REPLACE INTO explore_space_visits (space_key, user_id, name, is_member, last_visit)"
            " VALUES (?, ?, ?, ?, ?)",
            (key, str(int(user_id)), stored_name, 1 if is_member else 0, now),
        )
        conn.execute(
            "DELETE FROM explore_space_visits WHERE space_key = ? AND last_visit < ?",
            (key, now - VISIT_KEEP_SECONDS),
        )
    return True


def touch_space_visit(guild_id, user_id, now: float | None = None) -> None:
    """離開時把時間改成現在：「3 小時前來過」指的是離開的時候，不是進來的時候。"""
    if not str(guild_id).isdigit():
        return
    now = time.time() if now is None else float(now)
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE explore_space_visits SET last_visit = ? WHERE space_key = ? AND user_id = ?",
            (now, _space_key(guild_id), str(int(user_id))),
        )
        conn.commit()


def get_space_visits(guild_id, viewer_id=None, now: float | None = None) -> dict:
    """最近 7 天來過的成員（新的在前，不含看的人自己），以及其他伺服器訪客的人數。"""
    now = time.time() if now is None else float(now)
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT user_id, name, is_member, last_visit FROM explore_space_visits"
            " WHERE space_key = ? AND last_visit >= ? ORDER BY last_visit DESC",
            (_space_key(guild_id), now - VISIT_KEEP_SECONDS),
        ).fetchall()
    viewer = str(viewer_id) if viewer_id is not None else None
    members = [
        {"user_id": str(uid), "name": name or "", "ts": int(ts)}
        for uid, name, is_member, ts in rows
        if is_member and str(uid) != viewer
    ]
    others = sum(1 for uid, _name, is_member, _ts in rows if not is_member and str(uid) != viewer)
    return {
        "members": members[:VISIT_LIST_LIMIT],
        "more": max(0, len(members) - VISIT_LIST_LIMIT),
        "others": others,
    }


def _build_space_visits_payload(guild_id, user_id, guild_ids) -> dict:
    """門牌卡片的「最近來過的人」。不是成員的人看不到名單，只看得到自己的設定。"""
    can_see = _is_explore_server_member(guild_id, guild_ids)
    payload = {
        "hidden": is_visits_hidden(user_id),
        "can_see": can_see,
        "keep_days": VISIT_KEEP_SECONDS // 86400,
        "members": [],
        "more": 0,
        "others": 0,
    }
    if can_see:
        payload.update(get_space_visits(guild_id, user_id))
    return payload


def _build_space_server_payload(guild_id, server: dict) -> dict:
    """門牌：伺服器名稱與圖示（圖示走不用登入的代理路由，遊戲可以直接載入）。"""
    try:
        guild = bot.get_guild(int(guild_id))
    except (TypeError, ValueError):
        guild = None
    return {
        "name": getattr(guild, "name", None),
        "icon_url": f"/api/explore/icon/guild/{guild_id}" if guild is not None and getattr(guild, "icon", None) else None,
        "is_public": bool(server.get("is_public")),
    }


# --- 吉祥物 ---
# 每個伺服器空間都有一隻，在房間裡走來走去（位置由遊戲端用伺服器 id 與時間算，所有人看到的一樣）。
# 摸牠：每人隔 20 小時才再算一次「被摸了幾次」，不同的人來摸比同一個人一直摸更有意義。
# 心情看最後一次被摸的時間；等級跟著共同成長的時數，只是外觀，不發幣。
# 「今天誰摸過」的名單規則和最近來過的人一樣：只給成員看，其他伺服器的訪客與選擇不被列出的人只算人數。
# 管理員可以改名字、換動物、藏起來（藏起來時只有管理員看得到半透明的牠，用來再叫出來）。

MASCOT_SPECIES = ("shiba", "cat", "dog", "pig")
MASCOT_DEFAULT_SPECIES = "shiba"
MASCOT_EMOJI = {"shiba": "🐕", "cat": "🐈", "dog": "🐶", "pig": "🐷"}  # 和遊戲的卡片一樣
MASCOT_NAME_MAX = 16
# Lv.1～Lv.10 需要的共同成長時數。和家具解鎖的時數（1、2、4、8…小時）錯開，兩個通知才不會同時跳出來
MASCOT_LEVEL_HOURS = (0, 0.5, 3, 6, 10, 20, 36, 72, 120, 240)
MASCOT_COUNT_SECONDS = 20 * 3600  # 同一個人隔多久再摸才再算一次
MASCOT_TODAY_SECONDS = 24 * 3600
MASCOT_LONELY_SECONDS = 3 * 24 * 3600
MASCOT_KEEP_SECONDS = 14 * 24 * 3600
MASCOT_LIST_LIMIT = 12
MASCOT_PET_RATE_SECONDS = 1.5  # 連點只會擋掉，不算錯誤
_MASCOT_UNSET = object()


def mascot_level(minutes) -> int:
    hours = max(0, int(minutes or 0)) / 60
    return sum(1 for threshold in MASCOT_LEVEL_HOURS if hours >= threshold)


def mascot_mood(last_pet_at, now: float) -> str:
    """new：還沒被摸過；happy：一天內；ok：三天內；lonely：三天以上沒人摸。"""
    if not last_pet_at:
        return "new"
    age = now - float(last_pet_at)
    if age <= MASCOT_TODAY_SECONDS:
        return "happy"
    if age <= MASCOT_LONELY_SECONDS:
        return "ok"
    return "lonely"


def normalize_mascot_name(raw, guild_id) -> str | None:
    """合併空白、最多 16 字、用聊天禁字過濾；空字串代表用預設名字。"""
    if not isinstance(raw, str):
        return None
    text = " ".join(raw.split())[:MASCOT_NAME_MAX]
    if not text:
        return None
    filtered, _ = filter_chat_text(text, str(guild_id))
    return filtered


def _mascot_row(conn, key: str):
    return conn.execute(
        "SELECT species, name, hidden, pets_total, last_pet_at FROM explore_space_mascot WHERE space_key = ?",
        (key,),
    ).fetchone()


def _mascot_summary(species, name, minutes) -> dict:
    """目錄與完整卡片共用的外觀；等級依分鐘計算，不能先捨去不足一小時的部分。"""
    return {
        "species": species if species in MASCOT_SPECIES else MASCOT_DEFAULT_SPECIES,
        "name": name or None,
        "level": mascot_level(minutes),
    }


def get_space_mascot(guild_id, now: float | None = None) -> dict:
    """所有人都一樣的部分（廣播用）：種類、名字、等級、心情、次數。"""
    now = time.time() if now is None else float(now)
    key = _space_key(guild_id)
    with db.get_connection() as conn:
        row = _mascot_row(conn, key)
        today = conn.execute(
            "SELECT COUNT(*) FROM explore_mascot_pets WHERE space_key = ? AND last_at >= ?",
            (key, now - MASCOT_TODAY_SECONDS),
        ).fetchone()[0]
    species, name, hidden, total, last_pet_at = row or (MASCOT_DEFAULT_SPECIES, None, 0, 0, None)
    return {
        **_mascot_summary(species, name, get_space_growth_minutes(guild_id)),
        "hidden": bool(hidden),
        "mood": mascot_mood(last_pet_at, now),
        "pets_total": int(total or 0),
        "today": int(today or 0),
    }


def pet_space_mascot(guild_id, user_id, name, is_member: bool, now: float | None = None) -> dict:
    """摸一下。回傳 {"counted": 這次有沒有算進次數}。藏起來的吉祥物不能摸。"""
    now = time.time() if now is None else float(now)
    key = _space_key(guild_id)
    uid = str(int(user_id))
    with closing(db.get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        listed = bool(is_member) and not _visits_hidden_in(conn, int(uid))
        stored_name = str(name or "")[:VISIT_NAME_MAX] if listed else None
        row = _mascot_row(conn, key)
        if row is not None and row[2]:
            raise SpaceObjectError("mascot_hidden")
        previous = conn.execute(
            "SELECT last_counted FROM explore_mascot_pets WHERE space_key = ? AND user_id = ?", (key, uid)
        ).fetchone()
        counted = previous is None or now - float(previous[0] or 0) >= MASCOT_COUNT_SECONDS
        conn.execute(
            "INSERT OR REPLACE INTO explore_mascot_pets (space_key, user_id, name, is_member, last_counted, last_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (key, uid, stored_name, 1 if is_member else 0, now if counted else float(previous[0]), now),
        )
        if row is None:
            conn.execute(
                "INSERT INTO explore_space_mascot (space_key, species, name, hidden, pets_total, last_pet_at)"
                " VALUES (?, ?, NULL, 0, ?, ?)",
                (key, MASCOT_DEFAULT_SPECIES, 1 if counted else 0, now),
            )
        else:
            conn.execute(
                "UPDATE explore_space_mascot SET pets_total = pets_total + ?, last_pet_at = ? WHERE space_key = ?",
                (1 if counted else 0, now, key),
            )
        conn.execute(
            "DELETE FROM explore_mascot_pets WHERE space_key = ? AND last_at < ?", (key, now - MASCOT_KEEP_SECONDS)
        )
    return {"counted": counted}


def update_space_mascot(guild_id, *, species=None, name=_MASCOT_UNSET, hidden=None) -> None:
    """管理員的設定。name=None 代表改回預設名字；沒給的欄位不變。"""
    if species is not None and species not in MASCOT_SPECIES:
        raise SpaceObjectError("bad_species")
    key = _space_key(guild_id)
    with closing(db.get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _mascot_row(conn, key)
        current_species, current_name, current_hidden = (row[0], row[1], row[2]) if row else (MASCOT_DEFAULT_SPECIES, None, 0)
        new_species = species if species is not None else current_species
        new_name = current_name if name is _MASCOT_UNSET else name
        new_hidden = int(bool(hidden)) if hidden is not None else int(current_hidden or 0)
        if row is None:
            conn.execute(
                "INSERT INTO explore_space_mascot (space_key, species, name, hidden, pets_total, last_pet_at)"
                " VALUES (?, ?, ?, ?, 0, NULL)",
                (key, new_species, new_name, new_hidden),
            )
        else:
            conn.execute(
                "UPDATE explore_space_mascot SET species = ?, name = ?, hidden = ? WHERE space_key = ?",
                (new_species, new_name, new_hidden, key),
            )


def get_mascot_petters(guild_id, viewer_id=None, now: float | None = None) -> dict:
    """一天內摸過的人：有名字的成員（新的在前，不含看的人自己）與沒列出名字的人數；以及看的人自己摸過沒。"""
    now = time.time() if now is None else float(now)
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT user_id, name, last_at FROM explore_mascot_pets"
            " WHERE space_key = ? AND last_at >= ? ORDER BY last_at DESC",
            (_space_key(guild_id), now - MASCOT_TODAY_SECONDS),
        ).fetchall()
    viewer = str(viewer_id) if viewer_id is not None else None
    named = [
        {"user_id": str(uid), "name": name, "ts": int(ts)}
        for uid, name, ts in rows
        if name and str(uid) != viewer
    ]
    return {
        "petters": named[:MASCOT_LIST_LIMIT],
        "more": max(0, len(named) - MASCOT_LIST_LIMIT),
        "others": sum(1 for uid, name, _ts in rows if not name and str(uid) != viewer),
        "petted_by_me": any(str(uid) == viewer for uid, _name, _ts in rows),
    }


def _build_space_mascot_payload(guild_id, user_id, guild_ids, *, with_petters: bool = False) -> dict:
    """空間資料裡的吉祥物；卡片打開時（with_petters）再加上今天摸過的人，只有成員拿得到名單。"""
    now = time.time()
    payload = get_space_mascot(guild_id, now)
    petters = get_mascot_petters(guild_id, user_id, now)
    payload["petted_by_me"] = petters["petted_by_me"]
    payload["can_manage"] = _is_explore_guild_admin(guild_id, user_id)
    if with_petters:
        can_see = _is_explore_server_member(guild_id, guild_ids)
        payload["can_see"] = can_see
        payload["petters"] = petters["petters"] if can_see else []
        payload["more"] = petters["more"] if can_see else 0
        payload["others"] = petters["others"] if can_see else 0
    return payload


def is_space_mascot_hidden(guild_id) -> bool:
    with db.get_connection() as conn:
        row = _mascot_row(conn, _space_key(guild_id))
    return bool(row and row[2])


# --- 紀念品 ---
# 個人持有、不能交易的擺飾：
# - 旅人路標：第一次以訪客身分（不是成員）進入別的伺服器的空間。
# - 連帽熊玩偶：兩週內摸過 3 個不同空間的吉祥物（直接數 explore_mascot_pets，它本來就只留 14 天）。
# - 慶祝櫻桃派：吉祥物升級的那一輪，人在那個空間裡而且算在「一起待著」。
# - 金屬管：在管子世界打完第一章（完成 vill_boss）。這個功能上線前就打完的人，下次登入時補發。
# - 職人的筆電：打完第二章（首映會，完成 ch2_finale）。
# - 季節活動的限定紀念品（見下方「季節活動」）。
# 拿到就一直是你的。可以擺在自己能佈置的空間，每人每個空間一件，佔成員的個人額度。
# 不發幣、不給 XP；資料庫只記誰有哪一件、什麼時候拿到，不記在哪裡拿到。

SOUVENIR_TRAVELER = "souvenir_signpost"
SOUVENIR_MASCOT_FRIEND = "souvenir_hoodie_bear"
SOUVENIR_PARTY = "souvenir_cherry_pie"
SOUVENIR_MASCOT_SPACES = 3
SOUVENIR_CHAPTER_1 = "souvenir_metal_pipe"
SOUVENIR_CHAPTER_2 = "souvenir_remix_laptop"
# 完成這個任務（章節的最後一個）就拿到這件紀念品
QUEST_SOUVENIRS = {"vill_boss": SOUVENIR_CHAPTER_1, "ch2_finale": SOUVENIR_CHAPTER_2}


def _souvenir_ids() -> set[str]:
    return {item_id for item_id, item in _get_furniture_catalog().items() if item.get("souvenir")}


def get_user_souvenirs(user_id) -> list[str]:
    """持有的紀念品，依拿到的順序；目錄裡已經沒有的不回傳。"""
    try:
        uid = str(int(user_id))
    except (TypeError, ValueError):
        return []
    known = _souvenir_ids()
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT item_id FROM explore_inventory WHERE user_id = ? ORDER BY acquired_at, item_id", (uid,)
        ).fetchall()
    return [row[0] for row in rows if row[0] in known]


def has_souvenir(user_id, item_id) -> bool:
    return str(item_id) in get_user_souvenirs(user_id)


def grant_souvenir(user_id, item_id, now: float | None = None) -> bool:
    """給一件紀念品。這次才拿到時回傳 True；已經有了、或目錄裡沒有這件時回傳 False。"""
    if str(item_id) not in _souvenir_ids():
        return False
    now = time.time() if now is None else float(now)
    with db.get_connection() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO explore_inventory (user_id, item_id, acquired_at) VALUES (?, ?, ?)",
            (str(int(user_id)), str(item_id), now),
        )
        conn.commit()
    return cursor.rowcount == 1


def count_petted_spaces(user_id, now: float | None = None) -> int:
    """兩週內摸過幾個不同空間的吉祥物。"""
    now = time.time() if now is None else float(now)
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(DISTINCT space_key) FROM explore_mascot_pets WHERE user_id = ? AND last_at >= ?",
            (str(int(user_id)), now - MASCOT_KEEP_SECONDS),
        ).fetchone()
    return int(row[0] or 0)


def _user_sids(user_id) -> list[str]:
    with _session_lock:
        return [sid for sid, sess in socket_sessions.items() if str(sess.get("user_id")) == str(user_id)]


async def _notify_souvenirs(user_id, item_ids) -> None:
    """告訴這個人的每個連線拿到了哪幾件（遊戲跳卡片）。"""
    for sid in _user_sids(user_id):
        for item_id in item_ids:
            await sio.emit("souvenir_got", {"item_id": item_id}, to=sid)


async def _award_souvenir(user_id, item_id: str) -> bool:
    """給紀念品；這次才拿到時通知這個人的每個連線，並記一筆匿名計數。失敗只記 log，不往外丟。"""
    try:
        granted = await asyncio.to_thread(grant_souvenir, user_id, item_id)
    except Exception as exc:
        log(f"Explore souvenir grant failed: {exc}", level=logging.WARNING, module_name="Explore")
        return False
    if not granted:
        return False
    explore_metrics.record_souvenir(_metrics, item_id, "got")
    await _notify_souvenirs(user_id, [item_id])
    return True


def grant_quest_souvenirs(user_id, completed) -> list[str]:
    """完成的章節還沒拿到的紀念品補給他；回傳這次才拿到的。失敗只記 log，不往外丟。

    完成任務時呼叫，登入時也呼叫一次（補給這個功能上線前就打完的人）。沒完成任何章節的人不碰資料庫。
    """
    done = set(completed or ())
    pending = [item_id for quest_id, item_id in QUEST_SOUVENIRS.items() if quest_id in done]
    if not pending:
        return []
    try:
        owned = set(get_user_souvenirs(user_id))
        granted = [item_id for item_id in pending if item_id not in owned and grant_souvenir(user_id, item_id)]
    except Exception as exc:
        log(f"Explore quest souvenir grant failed: {exc}", level=logging.WARNING, module_name="Explore")
        return []
    for item_id in granted:
        explore_metrics.record_souvenir(_metrics, item_id, "got")
    return granted


# --- 季節活動 ---
# 活動寫在遊戲端的 data/ExploreSeasons.json（和家具目錄一樣，後端與遊戲讀同一份）。
# 活動期間：活動列出的地圖有天氣（下雪、天燈，遊戲自己畫）；在伺服器空間裡和別人一起待著
# （同一輪共同成長裡至少兩個人有在活動）就拿到那一季的紀念品。
# 有寫 greet（人數）的活動可以拜年，紀念品改成和那麼多個不同的人拜過年才拿到（見 on_season_greet）。
# 現在有沒有活動看伺服器的時間（UTC+8 的日期），不看玩家電腦的時鐘。

EXPLORE_SEASONS_PATH = os.path.join(EXPLORE_GAME_DIR, "data", "ExploreSeasons.json")
SEASON_WEATHERS = ("rain", "storm", "snow", "lanterns")  # lanterns 是遊戲自己加的天燈
SEASON_TOGETHER = 2  # 同一個空間這一輪至少幾個人有在活動，才算「和別人一起」
_seasons: list[dict] | None = None
_season_time = time.time  # 冒煙測試用：把時間撥到活動期間


def _parse_season_day(value) -> float | None:
    """UTC+8 那一天 0 點的時間戳；格式不對時回傳 None。"""
    try:
        day = datetime.date.fromisoformat(str(value))
    except ValueError:
        return None
    return datetime.datetime(day.year, day.month, day.day, tzinfo=explore_metrics._DAY_TZ).timestamp()


def _load_seasons(path: str = EXPLORE_SEASONS_PATH) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError) as exc:
        log(f"Explore seasons unavailable: {exc}", level=logging.WARNING, module_name="Explore")
        return []
    seasons = []
    for entry in (raw.get("seasons") if isinstance(raw, dict) else None) or []:
        if not isinstance(entry, dict):
            continue
        season_id = str(entry.get("id") or "").strip()
        start, end = _parse_season_day(entry.get("start")), _parse_season_day(entry.get("end"))
        if not season_id or start is None or end is None or end <= start:
            continue  # 日期寫錯的活動整個不算，不要變成永遠在辦
        try:
            power = min(9, max(1, int(entry.get("power") or 5)))
        except (TypeError, ValueError):
            power = 5
        greet = entry.get("greet")
        if isinstance(greet, bool) or not isinstance(greet, int) or greet < 1:
            greet = None  # 沒寫或寫錯就沒有拜年（紀念品照舊靠一起待著）
        seasons.append({
            "id": season_id,
            "start": start,
            "end": end,
            "name": str(entry.get("name") or ""),
            "hint": str(entry.get("hint") or ""),
            "weather": entry.get("weather") if entry.get("weather") in SEASON_WEATHERS else None,
            "power": power,
            "maps": [int(m) for m in entry.get("maps") or [] if isinstance(m, int) and not isinstance(m, bool)],
            "souvenir": str(entry.get("souvenir") or "") or None,
            "greet": greet,
        })
    return seasons


def _get_seasons() -> list[dict]:
    global _seasons
    if _seasons is None:
        _seasons = _load_seasons()
    return _seasons


def current_season(now: float | None = None) -> dict | None:
    """現在辦的活動；同時有好幾個時用檔案裡排在前面的。"""
    now = _season_time() if now is None else float(now)
    return next((season for season in _get_seasons() if season["start"] <= now < season["end"]), None)


def _season_payload(season: dict | None, *, now: float | None = None) -> dict | None:
    """給遊戲的活動內容。name、hint 是 zh-TW 原文，遊戲用自己的翻譯檔翻。"""
    if not season:
        return None
    return {
        "id": season["id"],
        "name": season["name"],
        "hint": season["hint"],
        "weather": season["weather"],
        "power": season["power"],
        "maps": list(season["maps"]),
        "souvenir": season["souvenir"],
        "greet": season["greet"],
        "ends_at": int(season["end"]),
        "remaining_seconds": max(0, season["end"] - (_season_time() if now is None else now)),
    }


# --- 拜年（有寫 greet 的季節活動） ---
# 面向站在旁邊的人按確定鍵，就是向他拜年：房間裡的人都看到他頭上冒出一句祝賀的話（遊戲隨機挑的那句由這裡決定，
# 大家看到的一樣），兩個人的提示列說誰向誰拜年。大廳（world）、伺服器空間、個人房間都可以。
# 兩個人之間只算一次，誰先拜都一樣、兩個人都算；和 greet 個不同的人拜過年就拿到那一季的紀念品。
# 只為了數人數記下誰和誰拜過年，活動結束 7 天後刪掉。不給 XP，匿名計數只記次數。

SEASON_GREET_PHRASES = 4  # 遊戲有幾句祝賀的話（ExploreSeason.js 的 GREETINGS）
SEASON_GREET_RATE_SECONDS = 2.0  # 同一個人兩次拜年至少隔幾秒
SEASON_GREET_PAIR_SECONDS = 30.0  # 再向同一個人拜年至少隔幾秒（不要拿來一直洗對方的提示列）
SEASON_GREET_REACH = 2  # 兩個人最多隔幾格（橫加直）。位置是遊戲回報的，留一格給網路延遲
SEASON_GREET_KEEP_SECONDS = 7 * 86400
SEASON_GREET_PRUNE_SECONDS = 3600
_greet_pruned_at = 0.0


def _greet_pair(user_id, other_id) -> tuple[int, int]:
    a, b = int(user_id), int(other_id)
    return (a, b) if a < b else (b, a)


def count_season_greetings(season_id: str, user_id) -> int:
    """這個人在這個活動裡和幾個不同的人拜過年（向他拜年的也算）。"""
    uid = int(user_id)
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM explore_season_greetings WHERE season_id = ? AND (user_a = ? OR user_b = ?)",
            (str(season_id), uid, uid),
        ).fetchone()
    return int(row[0] or 0)


def record_season_greeting(season_id: str, user_id, other_id, now: float | None = None) -> tuple[bool, dict[str, int]]:
    """記一次拜年。回傳（這兩個人是不是第一次互相拜年, {兩個人各自: 和幾個不同的人拜過年}）。"""
    now = time.time() if now is None else float(now)
    a, b = _greet_pair(user_id, other_id)
    if a == b:
        raise ValueError("cannot greet yourself")
    with db.get_connection() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO explore_season_greetings (season_id, user_a, user_b, greeted_at) VALUES (?, ?, ?, ?)",
            (str(season_id), a, b, now),
        )
        conn.commit()
        is_new = cursor.rowcount == 1
    return is_new, {str(uid): count_season_greetings(season_id, uid) for uid in (a, b)}


def prune_season_greetings(now: float | None = None) -> int:
    """刪掉結束超過 7 天、或檔案裡已經沒有的活動的拜年紀錄；回傳刪了幾列。"""
    now = time.time() if now is None else float(now)
    keep = [season["id"] for season in _get_seasons() if season["end"] + SEASON_GREET_KEEP_SECONDS > now]
    with db.get_connection() as conn:
        if keep:
            marks = ",".join("?" * len(keep))
            cursor = conn.execute(f"DELETE FROM explore_season_greetings WHERE season_id NOT IN ({marks})", keep)
        else:
            cursor = conn.execute("DELETE FROM explore_season_greetings")
        conn.commit()
    return cursor.rowcount


def _maybe_prune_season_greetings(now: float | None = None) -> None:
    """每分鐘的迴圈呼叫；一小時最多真的清一次。"""
    global _greet_pruned_at
    now = time.time() if now is None else float(now)
    if now - _greet_pruned_at < SEASON_GREET_PRUNE_SECONDS:
        return
    _greet_pruned_at = now
    prune_season_greetings(now)


# --- 按 F 致敬 ---
# 管子世界大草原有一座墓碑（「你上一次沒有保存的進度」），玩家可以按 F 致敬。
# 每個人只算一次；遊戲只拿得到總人數，不知道是誰按的。

def count_respects() -> int:
    with db.get_connection() as conn:
        row = conn.execute("SELECT COUNT(*) FROM explore_respects").fetchone()
    return int(row[0] or 0)


def pay_respects(user_id, now: float | None = None) -> tuple[bool, int]:
    """記一次致敬。回傳（這個人是不是第一次按, 目前總共幾個人按過）。"""
    now = time.time() if now is None else float(now)
    with db.get_connection() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO explore_respects (user_id, paid_at) VALUES (?, ?)",
            (int(user_id), now),
        )
        conn.commit()
        first = cursor.rowcount == 1
    return first, count_respects()


# --- 掛畫：伺服器自己的表情符號掛在牆上 ---
# 幾乎不花美術成本：每個伺服器的房間自然就不一樣，而且這些圖本來就由伺服器自己管理。
# 只用所有人都能用的自訂表情符號：整合服務（例如 Twitch）管理的、限定身分組的、
# 暫時不能用的（加成等級掉了）都不算。物件只記表情符號的 id 和當時的名字；
# 之後表情符號被刪掉，圖就載不到，畫框還在。
EMOJI_NAME_MAX = 32
PAINTING_EMOJI_LIMIT = 500
EMOJI_IMAGE_SIZE = 64  # Discord CDN 的 size 要是 16～4096 之間的 2 的次方；掛畫在畫面上是 48 像素


def _usable_emoji(emoji) -> bool:
    return bool(
        getattr(emoji, "id", None)
        and getattr(emoji, "available", True)
        and not getattr(emoji, "managed", False)
        and not getattr(emoji, "roles", None)
    )


def painting_emojis(guild) -> list[dict]:
    """掛畫可以選的表情符號，依名字排序。"""
    emojis = [emoji for emoji in (getattr(guild, "emojis", None) or ()) if _usable_emoji(emoji)]
    emojis.sort(key=lambda emoji: (str(emoji.name).lower(), int(emoji.id)))
    return [
        {"id": str(emoji.id), "name": str(emoji.name)[:EMOJI_NAME_MAX], "animated": bool(getattr(emoji, "animated", False))}
        for emoji in emojis[:PAINTING_EMOJI_LIMIT]
    ]


def find_painting_emoji(guild_id, emoji_id) -> dict | None:
    """這個伺服器能拿來掛的表情符號 {"id", "name"}；不是的話回傳 None。"""
    try:
        guild = bot.get_guild(int(guild_id))
        wanted = int(emoji_id)
    except (TypeError, ValueError):
        return None
    for emoji in getattr(guild, "emojis", None) or ():
        if getattr(emoji, "id", None) == wanted and _usable_emoji(emoji):
            return {"id": str(wanted), "name": str(emoji.name)[:EMOJI_NAME_MAX]}
    return None


# --- 貼圖海報：伺服器自己的貼圖貼在牆上 ---
# 和掛畫同一個想法，貼圖比表情符號大，所以用海報（沒有畫框、上面兩角貼膠帶）。
# Lottie 貼圖是向量動畫（JSON），遊戲畫不出來，不列出；暫時不能用的（加成等級掉了）也不算。
# 貼圖的網址不吃 size 參數（原圖最大 320×320），所以後端抓回來先縮小、動畫只取第一格，
# 每張海報不用下載原圖，快取也小。
STICKER_NAME_MAX = 32
PAINTING_STICKER_LIMIT = 200
STICKER_IMAGE_SIZE = 96  # 海報裡的貼圖在畫面上是 34 像素；留兩倍多給高解析度螢幕
STICKER_MAX_PIXELS = 1024 * 1024  # 比 Discord 的上限大很多；超過就不解碼
_PAINTING_STICKER_FORMATS = {"png", "apng", "gif"}


def _sticker_format(sticker) -> str:
    fmt = getattr(sticker, "format", None)
    return str(getattr(fmt, "name", fmt) or "").lower()


def _usable_sticker(sticker) -> bool:
    return bool(
        getattr(sticker, "id", None)
        and getattr(sticker, "available", True)
        and _sticker_format(sticker) in _PAINTING_STICKER_FORMATS
    )


def painting_stickers(guild) -> list[dict]:
    """海報可以選的貼圖，依名字排序。"""
    stickers = [sticker for sticker in (getattr(guild, "stickers", None) or ()) if _usable_sticker(sticker)]
    stickers.sort(key=lambda sticker: (str(sticker.name).lower(), int(sticker.id)))
    return [
        {"id": str(sticker.id), "name": str(sticker.name)[:STICKER_NAME_MAX]}
        for sticker in stickers[:PAINTING_STICKER_LIMIT]
    ]


def find_painting_sticker(guild_id, sticker_id) -> dict | None:
    """這個伺服器能拿來貼的貼圖 {"id", "name", "format"}；不是的話回傳 None。"""
    try:
        guild = bot.get_guild(int(guild_id))
        wanted = int(sticker_id)
    except (TypeError, ValueError):
        return None
    for sticker in getattr(guild, "stickers", None) or ():
        if getattr(sticker, "id", None) == wanted and _usable_sticker(sticker):
            return {"id": str(wanted), "name": str(sticker.name)[:STICKER_NAME_MAX], "format": _sticker_format(sticker)}
    return None


def _sticker_cdn_url(sticker: dict) -> str:
    # GIF 貼圖不在一般的 CDN 網址上（Discord 文件：media.discordapp.net/stickers/<id>.gif）
    if sticker["format"] == "gif":
        return f"https://media.discordapp.net/stickers/{sticker['id']}.gif"
    return f"https://cdn.discordapp.com/stickers/{sticker['id']}.png"


async def _touch_visit_later(guild_id, user_id) -> None:
    """離開空間時更新到訪時間；寫資料庫的部分放到執行緒，失敗只記 log。"""
    if not guild_id or not str(guild_id).isdigit() or not user_id:
        return
    try:
        await asyncio.to_thread(touch_space_visit, guild_id, user_id)
    except Exception as exc:
        log(f"Explore visit update failed: {exc}", level=logging.WARNING, module_name="Explore")


def get_available_skins(user_id: int | None = None) -> list[dict]:
    """Full skin catalog; when user_id is given, mark ownership."""
    owned = get_user_owned_skins(int(user_id)) if user_id is not None else set()
    result = []
    for skin in SKIN_CATALOG:
        entry = {
            "id": skin["id"],
            "name": _skin_name(skin),
            "price": int(skin.get("price") or 0),
            "icon_url": None,
        }
        if user_id is not None:
            entry["owned"] = skin["id"] in owned
        result.append(entry)
    return result


# --- Music Integration ---

# ── Thumbnail proxy cache ──────────────────────────────────────────────────────
# Maps  UUID  →  {url: str, expires_at: float}
# Maps  URL   →  UUID  (reverse; for deduplication)
_thumb_by_uuid: dict[str, dict] = {}
_thumb_by_url:  dict[str, str]  = {}
_thumb_lock     = threading.Lock()
_THUMB_TTL      = 30 * 60   # seconds — long enough to outlive any single track
_THUMB_MAX      = 300       # hard cap; oldest entries evicted when exceeded


def _thumb_cleanup_locked() -> None:
    """Evict all expired entries. Must be called while holding _thumb_lock."""
    now = time.time()
    expired = [uid for uid, v in _thumb_by_uuid.items() if v['expires_at'] <= now]
    for uid in expired:
        url = _thumb_by_uuid.pop(uid, {}).get('url')
        if url:
            _thumb_by_url.pop(url, None)


def _get_thumbnail_proxy_url(raw_url: str | None) -> str | None:
    """
    Register *raw_url* in the proxy cache and return its proxy path.
    Returns None when raw_url is falsy.
    """
    if not raw_url:
        return None
    with _thumb_lock:
        _thumb_cleanup_locked()

        uid = _thumb_by_url.get(raw_url)
        if uid and uid in _thumb_by_uuid:
            # Refresh TTL so actively-played thumbnails stay alive
            _thumb_by_uuid[uid]['expires_at'] = time.time() + _THUMB_TTL
            return f'/api/explore/music/thumbnail/{uid}'

        # Enforce hard cap — evict the entry that expires soonest
        if len(_thumb_by_uuid) >= _THUMB_MAX:
            oldest = min(_thumb_by_uuid, key=lambda k: _thumb_by_uuid[k]['expires_at'])
            old_url = _thumb_by_uuid.pop(oldest, {}).get('url')
            if old_url:
                _thumb_by_url.pop(old_url, None)

        uid = str(_uuid_mod.uuid4())
        _thumb_by_uuid[uid] = {'url': raw_url, 'expires_at': time.time() + _THUMB_TTL}
        _thumb_by_url[raw_url] = uid
    return f'/api/explore/music/thumbnail/{uid}'


def _run_async(coro, timeout: float = 10.0):
    """Run an async coroutine from a synchronous (Flask) handler thread."""
    loop = bot.loop
    if loop is None or not loop.is_running():
        raise RuntimeError("Bot event loop is not running")
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    return future.result(timeout=timeout)


def _fire_on_bot_loop(coro) -> bool:
    """從 Flask 執行緒把協程丟到 bot 的事件迴圈，不等結果。排不進去就丟掉並回傳 False（只記 log）。"""
    try:
        asyncio.run_coroutine_threadsafe(coro, bot.loop)
        return True
    except Exception as exc:
        coro.close()
        log(f"Explore could not schedule {getattr(coro, '__name__', 'task')}: {exc}", level=logging.WARNING, module_name="Explore")
        return False


def _get_music_state(guild_id: int) -> dict | None:
    """Return current music info dict for a guild, or None if nothing is playing."""
    if not _music_available:
        return None
    guild = bot.get_guild(guild_id)
    if not guild:
        return None
    player = guild.voice_client
    if not player:
        return None

    # Radio mode — read from Music cog's cached info
    session = _music_mod.get_session(guild_id)
    station_key = session.radio_station if session is not None else None
    if station_key:
        music_cog = bot.get_cog("Music")
        radio_info: dict = (music_cog._get_radio_info(station_key) if music_cog else {}) or {}
        return {
            "title": radio_info.get("title") or f"📻 {station_key}",
            "author": radio_info.get("artist"),
            "thumbnail": _get_thumbnail_proxy_url(radio_info.get("thumbnail")),
            "url": radio_info.get("url"),
            "current": None,
            "is_paused": bool(getattr(player, 'is_paused', False)),
            "is_radio": True,
        }

    current = getattr(player, 'current', None)
    if not current:
        return None
    return {
        "title": getattr(current, 'title', None),
        "author": getattr(current, 'author', None),
        "thumbnail": _get_thumbnail_proxy_url(getattr(current, 'thumbnail', None)),
        "url": getattr(current, 'uri', None),
        "current": int(getattr(player, 'position', 0) // 1000),
        "is_paused": bool(getattr(player, 'is_paused', False)),
        "is_radio": False,
    }


def _is_music_context_available(guild_id: int) -> bool:
    guild = bot.get_guild(guild_id)
    if not guild:
        return False
    player = guild.voice_client
    return bool(player and player.channel)


async def _emit_music_update(guild_id: int) -> None:
    """Broadcast music_update to all Socket.IO clients in the guild room."""
    gid_str = str(guild_id)
    state = _get_music_state(guild_id)
    available = _is_music_context_available(guild_id)
    if state:
        await sio.emit("music_update", {"guild_id": gid_str, "playing": True, "available": available, **state}, room=_music_room_name(gid_str))
    else:
        await sio.emit("music_update", {"guild_id": gid_str, "playing": False, "available": available}, room=_music_room_name(gid_str))
    # 在遊戲裡按了播放器：空間裡的自動風琴不用等下一輪就跟著變
    await _sync_space_music(gid_str)


# --- 自動風琴：伺服器空間裡跟著 Yee 在這個伺服器播放的音樂演奏 ---
# 只給看得到 bot 所在語音頻道的成員（和在 Discord 裡看得到的範圍一樣）。不含播放進度，也不記錄任何東西。
SPACE_MUSIC_TICK_SECONDS = 10  # Discord 那邊換歌、暫停、停止時，最多晚這麼久反映到空間裡
_SPACE_MUSIC_SILENT = (False,)
_space_music_sent: dict[str, tuple] = {}  # sid -> 上次送給這條連線的內容；一樣就不再送
_music_member_lookups: set[tuple[str, str]] = set()  # 查過成員的 (伺服器, 玩家)，每個程序只查一次


def _space_music_payload(guild_id) -> dict:
    """這個伺服器現在播放的音樂；沒在播放時只有 playing: False。"""
    try:
        state = _get_music_state(int(guild_id))
    except (TypeError, ValueError):
        state = None
    if not state:
        return {"guild_id": str(guild_id), "playing": False}
    return {
        "guild_id": str(guild_id),
        "playing": True,
        "title": state.get("title"),
        "author": state.get("author"),
        "thumbnail": state.get("thumbnail"),
        "url": state.get("url"),
        "is_paused": bool(state.get("is_paused")),
        "is_radio": bool(state.get("is_radio")),
    }


def _space_music_signature(payload: dict) -> tuple:
    if not payload.get("playing"):
        return (payload.get("guild_id"),) + _SPACE_MUSIC_SILENT
    return (
        payload.get("guild_id"), True, payload.get("title"), payload.get("author"),
        payload.get("url"), payload.get("is_paused"), payload.get("is_radio"),
    )


async def _space_viewer_member(guild_id, user_id):
    """算頻道權限用的 Member；快取裡沒有時向 Discord 查一次（每個程序每人只查一次），查不到回傳 None。"""
    try:
        gid, uid = str(int(guild_id)), str(int(user_id))
    except (TypeError, ValueError):
        return None
    guild = bot.get_guild(int(gid))
    if guild is None:
        return None
    member = guild.get_member(int(uid))
    if member is None and (gid, uid) not in _music_member_lookups:
        # bot 開機時不載入全部成員；第一次遇到時向 Discord 查一次（查到會放進快取），之後不再查
        _music_member_lookups.add((gid, uid))
        _is_member, member = await _lookup_guild_member(gid, uid)
    return member


async def _music_channel_viewer(guild_id, user_id) -> bool:
    """玩家看得到 bot 正在播放的語音頻道：是伺服器成員，而且有「檢視頻道」權限。"""
    try:
        guild = bot.get_guild(int(guild_id))
    except (TypeError, ValueError):
        return False
    channel = getattr(getattr(guild, "voice_client", None), "channel", None)
    if channel is None:
        return False
    member = await _space_viewer_member(guild_id, user_id)
    if member is None:
        return False
    try:
        return bool(getattr(channel.permissions_for(member), "view_channel", False))
    except Exception:
        return False


async def _sync_space_music(guild_id=None, sid=None, force: bool = False) -> None:
    """
    讓伺服器空間裡每條連線的自動風琴和現在播放的音樂一致，內容變了才送 space_music。
    看不到 bot 所在語音頻道的人收不到曲名；原本收得到、後來看不到（或停止播放）的人會收到 playing: False。
    guild_id、sid 都是 None 時檢查所有伺服器空間（大廳不算）。
    force：不管之前送過什麼都送一次（剛進空間時，遊戲會把之前收到的狀態當作過期）。
    """
    with _session_lock:
        targets = [
            (target_sid, str(sess.get("guild_id")), sess.get("user_id"), sess.get("auth_token"))
            for target_sid, sess in socket_sessions.items()
            if str(sess.get("guild_id") or "").isdigit()
            and (guild_id is None or str(sess.get("guild_id")) == str(guild_id))
            and (sid is None or target_sid == sid)
        ]
        live = set(socket_sessions)
    for gone in [target_sid for target_sid in _space_music_sent if target_sid not in live]:
        _space_music_sent.pop(gone, None)

    payloads: dict[str, dict] = {}
    for target_sid, gid, user_id, token in targets:
        if gid not in payloads:
            payloads[gid] = _space_music_payload(gid)
        payload = payloads[gid]
        if payload["playing"] and not (_auth_token_valid(token) and await _music_channel_viewer(gid, user_id)):
            payload = {"guild_id": gid, "playing": False}
        signature = _space_music_signature(payload)
        previous = _space_music_sent.get(target_sid)
        if previous == signature and not force:
            continue
        _space_music_sent[target_sid] = signature
        if previous is None and not payload["playing"] and not force:
            continue  # 還沒送過，現在也沒在播：風琴本來就是安靜的
        await sio.emit("space_music", payload, to=target_sid)


async def _space_music_loop() -> None:
    """每 10 秒一次：在 Discord 裡點歌、換歌、暫停或停止時，空間裡的自動風琴跟著變。"""
    while True:
        await sio.sleep(SPACE_MUSIC_TICK_SECONDS)
        try:
            await _sync_space_music()
        except Exception as exc:
            log(f"Explore space music sync failed: {exc}", level=logging.WARNING, module_name="Explore")


# --- 語音看板：伺服器空間裡顯示誰在語音頻道 ---
# 擁有者在 2026-12-12 同意顯示「在語音頻道但沒開 Activity」的人（提案第 9 節第 5 題），預設開或關交給我：
# - 每個人只看得到自己在 Discord 裡看得到的語音頻道（檢視頻道權限），和 Discord 側欄看到的一樣；
#   其他伺服器來的訪客看不到名單。bot 不列出。
# - 要有人在空間裡擺了語音看板才會送；管理員可以關掉（explore_config 的 voice_board，預設開）。
# - 不記錄任何東西：只在記憶體裡記上次送給每條連線的內容，一樣就不再送。
SPACE_VOICE_TICK_SECONDS = 30  # 進出語音頻道會馬上送；這是補漏（頻道權限、暱稱改了）的週期
VOICE_CHANNEL_LIMIT = 8
VOICE_MEMBER_LIMIT = 12  # 每個頻道最多列幾個名字，其餘只算人數
VOICE_NAME_MAX = 32
VOICE_CHANNEL_NAME_MAX = 40
_space_voice_sent: dict[str, str] = {}  # sid -> 上次送給這條連線的內容


def space_has_voice_board(guild_id) -> bool:
    catalog = _get_furniture_catalog()
    return any(catalog[o["item_id"]].get("voice") for o in get_space_objects(guild_id))


def _guild_voice_channels(guild) -> list:
    """語音與舞台頻道，大致照 Discord 側欄的順序（沒有分類的在前，再依分類、頻道的位置）。"""
    channels = list(getattr(guild, "voice_channels", None) or ()) + list(getattr(guild, "stage_channels", None) or ())

    def order(channel):
        category = getattr(channel, "category", None)
        return (getattr(category, "position", -1) if category is not None else -1, getattr(channel, "position", 0), int(channel.id))

    return sorted(channels, key=order)


def _voice_member_entry(member) -> dict:
    state = getattr(member, "voice", None)
    return {
        "user_id": str(member.id),
        "name": str(getattr(member, "display_name", None) or getattr(member, "name", None) or "")[:VOICE_NAME_MAX],
        "muted": bool(getattr(state, "self_mute", False) or getattr(state, "mute", False)),
        "deafened": bool(getattr(state, "self_deaf", False) or getattr(state, "deaf", False)),
    }


def _space_voice_view(guild, viewer) -> dict:
    """viewer 看得到的語音頻道裡有誰（不含 bot、沒有人的頻道不列）。"""
    channels, total = [], 0
    for channel in _guild_voice_channels(guild):
        try:
            if not getattr(channel.permissions_for(viewer), "view_channel", False):
                continue
        except Exception:
            continue
        people = [m for m in (getattr(channel, "members", None) or ()) if not getattr(m, "bot", False)]
        if not people:
            continue
        total += len(people)
        people.sort(key=lambda m: (str(getattr(m, "display_name", None) or "").lower(), int(m.id)))
        channels.append({
            "id": str(channel.id),
            "name": str(getattr(channel, "name", None) or "")[:VOICE_CHANNEL_NAME_MAX],
            "members": [_voice_member_entry(m) for m in people[:VOICE_MEMBER_LIMIT]],
            "more": max(0, len(people) - VOICE_MEMBER_LIMIT),
        })
    return {
        "channels": channels[:VOICE_CHANNEL_LIMIT],
        "more_channels": max(0, len(channels) - VOICE_CHANNEL_LIMIT),
        "total": total,
    }


async def _space_voice_payload(guild_id: str, user_id, guild_ids, token) -> dict:
    """送給一位玩家的語音看板內容：關掉時只有 enabled: False，不是成員時 visible: False。"""
    server = get_explore_server(int(guild_id)) or {}
    if not server.get("voice_board", True):
        return {"guild_id": guild_id, "enabled": False}
    hidden = {"guild_id": guild_id, "enabled": True, "visible": False}
    if not (_auth_token_valid(token) and _is_explore_server_member(guild_id, set(guild_ids or ()))):
        return hidden
    guild = bot.get_guild(int(guild_id))
    member = await _space_viewer_member(guild_id, user_id)
    if guild is None or member is None:
        return hidden
    return {"guild_id": guild_id, "enabled": True, "visible": True, **_space_voice_view(guild, member)}


async def _sync_space_voice(guild_id=None, sid=None, force: bool = False) -> None:
    """
    讓伺服器空間裡的語音看板和語音頻道一致，內容變了才送 space_voice。空間裡沒有語音看板時什麼都不送。
    guild_id、sid 都是 None 時檢查所有伺服器空間（大廳不算）。force：不管之前送過什麼都送一次。
    """
    with _session_lock:
        targets = [
            (target_sid, str(sess.get("guild_id")), sess.get("user_id"), list(sess.get("guild_ids") or []), sess.get("auth_token"))
            for target_sid, sess in socket_sessions.items()
            if str(sess.get("guild_id") or "").isdigit()
            and (guild_id is None or str(sess.get("guild_id")) == str(guild_id))
            and (sid is None or target_sid == sid)
        ]
        live = set(socket_sessions)
    for gone in [target_sid for target_sid in _space_voice_sent if target_sid not in live]:
        _space_voice_sent.pop(gone, None)

    boards: dict[str, bool] = {}
    for target_sid, gid, user_id, guild_ids, token in targets:
        if gid not in boards:
            boards[gid] = await asyncio.to_thread(space_has_voice_board, gid)
        if not boards[gid]:
            _space_voice_sent.pop(target_sid, None)  # 之後擺了看板要重新送
            continue
        payload = await _space_voice_payload(gid, user_id, guild_ids, token)
        signature = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        if _space_voice_sent.get(target_sid) == signature and not force:
            continue
        _space_voice_sent[target_sid] = signature
        await sio.emit("space_voice", payload, to=target_sid)


async def _sync_space_voice_safely(guild_id=None, sid=None, force: bool = False) -> None:
    try:
        await _sync_space_voice(guild_id, sid=sid, force=force)
    except Exception as exc:
        log(f"Explore voice board sync failed: {exc}", level=logging.WARNING, module_name="Explore")


async def _space_voice_loop() -> None:
    """每 30 秒一次補漏：頻道權限、暱稱改了，或漏掉的語音事件。"""
    while True:
        await sio.sleep(SPACE_VOICE_TICK_SECONDS)
        await _sync_space_voice_safely()


def _find_user_music_guild(user_id: int):
    """
    Find the first guild where this user AND the bot are in the same voice channel.
    Returns (guild, guild_id) on success, or (None, None).
    """
    for guild in bot.guilds:
        player = guild.voice_client
        if not player or not player.channel:
            continue
        member = guild.get_member(user_id)
        if not member or not member.voice or not member.voice.channel:
            continue
        if member.voice.channel.id == player.channel.id:
            return guild, guild.id
    return None, None


# Music.Reply.code -> HTTP status for the web controls
_MUSIC_ERROR_STATUS = {
    "no_member": 403,
    "not_dj": 403,
    "locked": 403,
    "wrong_channel": 403,
    "not_in_voice": 403,
    "cannot_vote": 403,
    "radio": 400,
    "invalid": 400,
    "invalid_action": 400,
    "not_seekable": 400,
    "no_session": 404,
    "nothing_playing": 404,
    "no_recommendations": 404,
    "recommend_failed": 502,
}


async def _music_api_call(guild, user_id: int, action: str, data=None):
    """Run a music control as the caller (same owner/vote rules as Discord). None = Music not loaded."""
    music_cog = bot.get_cog("Music")
    if music_cog is None or not hasattr(music_cog, "api_action"):
        return None
    member = guild.get_member(user_id)
    with i18n.use_locale(i18n.resolve_locale(user_id=user_id, guild_id=guild.id)):
        return await music_cog.api_action(guild, member, action, data)


def _music_api_payload(reply, action: str) -> tuple[dict, int]:
    """Convert a Music.Reply into (json body, http status)."""
    if reply.ok:
        body = {"success": True, "action": action, **(reply.data or {})}
        if reply.code == "vote":
            body["vote"] = True
            body["message"] = reply.content
            return body, 202
        return body, 200
    return {"error": reply.content or "Music action failed", "code": reply.code}, _MUSIC_ERROR_STATUS.get(reply.code, 500)


def _verify_user_in_voice_channel(guild_id: int, user_id: int) -> bool:
    """Return True only if the user is in the same voice channel as the bot right now."""
    guild = bot.get_guild(guild_id)
    if not guild:
        return False
    player = guild.voice_client
    if not player or not player.channel:
        return False
    member = guild.get_member(user_id)
    if not member or not member.voice or not member.voice.channel:
        return False
    return member.voice.channel.id == player.channel.id


# --- Routes ---

def _exchange_discord_code(code: str) -> tuple[str | None, int]:
    """Exchange an OAuth code for a Discord access token.

    Returns (access_token, upstream_status); upstream_status is 0 when Discord was unreachable.
    """
    data = {
        "client_id": bot.application_id,
        "client_secret": config("client_secret"),
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": "https://url.truc/"
    }
    try:
        response = requests.post("https://discord.com/api/oauth2/token", data=data, timeout=10)
    except requests.RequestException as exc:
        log(f"Discord token exchange failed: {exc}", level=logging.WARNING, module_name="Explore")
        return None, 0
    if response.status_code != 200:
        return None, response.status_code
    try:
        return (response.json() or {}).get("access_token"), 200
    except ValueError:
        return None, 502


@app.route("/api/explore/authenticate", methods=["POST"])
@_login_entry_guard
def explore_authenticate():
    """Legacy first login step (clients before /api/explore/auth/session)."""
    code = (request.get_json(silent=True) or {}).get("code")
    if not code:
        return jsonify({"error": "Missing code"}), 400

    access_token, upstream_status = _exchange_discord_code(str(code))
    if upstream_status == 0:
        return jsonify({"error": "Failed to exchange code for token"}), 502
    if upstream_status != 200:
        return jsonify({"error": "Failed to exchange code for token"}), 500
    return jsonify({"token": access_token})


@app.route("/api/explore/me", methods=["GET"])
@_require_explore_auth
def explore_me():
    user_id = int(g.explore_user['user_id'])
    username = g.explore_user.get('username', 'Unknown')
    skin_id = get_user_skin(user_id)
    return jsonify({
        'name': username,
        'skin_id': skin_id,
        'locale': g.explore_user.get('locale') or i18n.DEFAULT_LOCALE,
    })


@app.route('/api/explore/me/save-data', methods=['GET', 'POST'])
@_require_explore_auth
def explore_my_save_data():
    user_id = int(g.explore_user['user_id'])

    if request.method == 'GET':
        has_save, save_data = get_explore_save_data(user_id)
        return jsonify({
            'has_save': has_save,
            **save_data,
        })

    payload = request.get_json(silent=True) or {}
    try:
        save_data = set_explore_save_data(user_id, payload)
    except SaveConflict:
        return jsonify({'success': False, 'error': t('explore.err.save_conflict')}), 409
    if save_data is None:
        return jsonify({'success': False, 'error': t('common.err.generic')}), 503
    return jsonify({
        'success': True,
        **save_data,
    })


@app.route('/api/explore/auth/discord-token', methods=['POST'])
@_login_entry_guard
def explore_auth_discord_token():
    """Verify a Discord user token and exchange it for an Explore auth_token."""
    _cleanup_auth_tokens()
    data = request.get_json(silent=True) or {}
    discord_token = data.get('discord_token') or data.get('token')
    if not discord_token:
        return jsonify({'error': 'Missing discord_token'}), 400

    d_user = _verify_discord_user_token(str(discord_token))
    if not d_user:
        return jsonify({'error': 'Invalid Discord token'}), 401

    user_id = int(d_user['id'])
    username = d_user.get('username') or d_user.get('global_name') or str(user_id)
    guild_ids = _fetch_discord_user_guild_ids(str(discord_token))

    auth_token = _issue_explore_auth_token(
        user_id=user_id,
        username=username,
        guild_ids=guild_ids,
        discord_token=str(discord_token),
    )
    return jsonify({
        'auth_token': auth_token,
        'expires_in': AUTH_TOKEN_TTL_SECONDS,
    })


@app.route('/api/explore/auth/session', methods=['POST'])
@_login_entry_guard
def explore_auth_session():
    """Log in with one round trip.

    Takes an OAuth `code` (first login) or a `discord_token` the client already holds (after a
    bot restart) and returns the Explore auth_token together with everything the client needs
    to start: profile, story save and quest state.
    """
    _cleanup_auth_tokens()
    data = request.get_json(silent=True) or {}
    code = data.get('code')
    discord_token = data.get('discord_token')
    # 從 Discord 開啟時遊戲網址上的 instance_id 與 guild_id：只用來決定落點與個人房間的訪客權限，
    # instance 一定要向 Discord 確認過本人在裡面才算數
    instance_id = data.get('instance_id') if valid_activity_instance_id(data.get('instance_id')) else None
    launch_guild_id = str(data.get('guild_id') or '')
    launch_guild_id = launch_guild_id if launch_guild_id.isdigit() else None
    exchanged = False
    if code:
        discord_token, upstream_status = _exchange_discord_code(str(code))
        if not discord_token:
            if upstream_status == 0 or upstream_status >= 500:
                return jsonify({'error': 'Discord is unavailable'}), 502
            return jsonify({'error': 'Invalid code'}), 401
        exchanged = True
    elif not discord_token:
        return jsonify({'error': 'Missing code or discord_token'}), 400
    discord_token = str(discord_token)

    # The identity check, the guild list and the Activity instance are independent Discord calls: run them side by side.
    guilds_future = _login_executor.submit(_fetch_discord_user_guild_ids, discord_token)
    instance_future = _login_executor.submit(_fetch_activity_instance, instance_id) if instance_id else None
    d_user = _verify_discord_user_token(discord_token)
    if not d_user:
        guilds_future.cancel()
        if instance_future is not None:
            instance_future.cancel()
        return jsonify({'error': 'Invalid Discord token'}), 401
    try:
        guild_ids = guilds_future.result(timeout=15)
    except Exception:
        guild_ids = set()

    user_id = int(d_user['id'])
    username = d_user.get('username') or d_user.get('global_name') or str(user_id)
    activity = None
    if instance_future is not None:
        try:
            activity = verify_activity_instance(instance_id, user_id, instance_future.result(timeout=10))
            if activity:
                record_activity_member(activity["instance_id"], user_id, username)
        except Exception as exc:
            log(f"Explore activity check failed: {exc}", level=logging.WARNING, module_name="Explore")
            activity = None
    auth_token = _issue_explore_auth_token(
        user_id=user_id,
        username=username,
        guild_ids=guild_ids,
        discord_token=discord_token,
        instance_id=activity["instance_id"] if activity else None,
    )
    has_save, save_data = get_explore_save_data(user_id)
    locale = auth_tokens[auth_token]['locale']
    with i18n.use_locale(locale):
        quests = build_quest_state_payload(user_id)
    grant_quest_souvenirs(user_id, quests['completed'])
    payload = {
        'auth_token': auth_token,
        'expires_in': AUTH_TOKEN_TTL_SECONDS,
        'user': {
            'id': str(user_id),
            'name': username,
            'skin_id': get_user_skin(user_id),
            'locale': locale,
        },
        'save': {'has_save': has_save, **save_data},
        'quests': quests,
    }
    if instance_id:
        # 從 Discord 開啟：先去哪裡（私訊裡開啟時是房東的個人房間）
        payload['landing'] = decide_landing(user_id, username, launch_guild_id, activity)
        if payload['landing']['kind'] == 'home':
            explore_metrics.record_home(_metrics, "landed")
    if exchanged:
        # The client hands this to the Discord SDK; a token it sent us is not echoed back.
        payload['discord_token'] = discord_token
    return jsonify(payload)


@app.route('/api/explore/servers', methods=['GET'])
@_require_explore_auth
def explore_get_accessible_servers():
    """List accessible servers with icon url + name + member count + in-space count."""
    guild_ids = _get_request_explore_guild_ids(refresh=True)
    result = []
    for gid in get_all_server_config_key("explore_config"):
        server = get_explore_server(int(gid))
        if not server or not server.get("enabled"):
            continue
        guild = bot.get_guild(int(gid))
        if not guild:
            continue
        gid_str = str(gid)
        is_member = _is_explore_server_member(gid_str, guild_ids)
        if not is_member and not server.get("is_public"):
            continue
        result.append(_build_explore_server_payload(guild, server, guild_ids, int(g.explore_user["user_id"])))

    result.sort(key=lambda entry: (not entry.get("is_member", False), entry.get("name", "").lower(), entry["id"]))
    return jsonify(result)


@app.route('/api/explore/server/<guild_id>', methods=['GET'])
@_require_explore_auth
def explore_get_server_info(guild_id: str):
    """Return server info: icon url + name + member count + in-space count."""
    gid = str(guild_id)
    if not gid.isdigit():
        return jsonify({'error': 'Not found'}), 404
    server = get_explore_server(int(gid))
    if not server or not server.get('enabled'):
        return jsonify({'error': 'Server not enabled'}), 404

    guild_ids = _get_request_explore_guild_ids(refresh=True)
    if not _can_access_explore_server(server, gid, guild_ids):
        return jsonify({'error': 'Forbidden'}), 403

    guild = bot.get_guild(int(gid))
    if not guild:
        return jsonify({'error': 'Guild not found'}), 404

    return jsonify(_build_explore_server_payload(guild, server, guild_ids, int(g.explore_user["user_id"])))


# --- 街：公開空間目錄（大廳的看板）與隨機拜訪 ---
# 只列「任何人都進得去」的空間：開啟、公開、而且不用先加入伺服器。伺服器清單本來就對所有人列出這些，
# 這裡沒有多露出別的伺服器。每一列只有大家都看得到的東西：名稱、圖示、現在在裡面的人數、
# 共同成長的小時、最近 7 天來過幾位（只有人數）、吉祥物（藏起來時不列）。
# 隨機拜訪從目錄裡挑一間別人的空間（不含現在所在的、自己是成員的）：現在有人的、最近有人來的比較容易被挑到。

DIRECTORY_LIMIT = 30
_DIRECTORY_BATCH_SIZE = 500  # 加上時間參數也不超過舊版 SQLite 的 999 個參數上限


def _directory_details(keys: list[str]) -> dict:
    """只查公開空間。以候選清單為主表，沒有成長、到訪或吉祥物紀錄的新家也會列出。"""
    details = {}
    cutoff = time.time() - VISIT_KEEP_SECONDS
    with closing(db.get_connection()) as conn:
        for start in range(0, len(keys), _DIRECTORY_BATCH_SIZE):
            batch = keys[start:start + _DIRECTORY_BATCH_SIZE]
            values = ",".join(["(?)"] * len(batch))
            rows = conn.execute(f"""
                WITH spaces(space_key) AS (VALUES {values})
                SELECT s.space_key, COALESCE(g.minutes, 0),
                       (SELECT COUNT(*) FROM explore_space_visits v
                        WHERE v.space_key = s.space_key AND v.last_visit >= ?),
                       m.species, m.name, m.hidden
                FROM spaces s
                LEFT JOIN explore_space_growth g ON g.space_key = s.space_key
                LEFT JOIN explore_space_mascot m ON m.space_key = s.space_key
            """, (*batch, cutoff))
            for key, minutes, recent, species, name, hidden in rows:
                details[key] = {
                    "hours": int(minutes) // 60,
                    "recent": recent,
                    "mascot": None if hidden else _mascot_summary(species, name, minutes),
                }
    return details


def get_space_directory(guild_ids) -> list[dict]:
    """公開空間目錄：現在有人的排前面，再看最近的到訪、共同成長。"""
    guilds = {}
    for gid, raw in (get_all_server_config_key("explore_config") or {}).items():
        server = _normalize_explore_server_config(raw)
        if not server["enabled"] or not server["is_public"] or server["require_join"]:
            continue
        try:
            guild = bot.get_guild(int(gid))
        except (TypeError, ValueError):
            continue
        if guild:
            guilds[_space_key(guild.id)] = guild
    if not guilds:
        return []

    details = _directory_details(list(guilds))
    member_ids = {str(gid) for gid in guild_ids or ()}
    entries = []
    for key, guild in guilds.items():
        gid = str(guild.id)
        with _presence_lock:
            inside = len(space_presence.get(gid, ()))
        entries.append({
            "id": gid,
            "name": str(guild.name or ""),
            "icon_url": "/api/explore/icon/guild/" + gid if guild.icon else None,
            "is_member": gid in member_ids,
            "inside": inside,
            **details[key],
        })
    entries.sort(key=lambda e: (-e["inside"], -e["recent"], -e["hours"], e["name"].lower(), e["id"]))
    return entries[:DIRECTORY_LIMIT]


def directory_weight(entry: dict) -> float:
    """隨機拜訪的權重：每間都有機會，現在有人、最近有人來、待得久的比較容易被挑到。"""
    return 1.0 + 3.0 * min(int(entry["inside"]), 5) + min(int(entry["recent"]), 10) + min(int(entry["hours"]), 24) / 6


def pick_random_space(entries: list[dict], exclude=None, rng=None) -> dict | None:
    rng = rng or random
    candidates = [e for e in entries if not e["is_member"] and e["id"] != str(exclude or "")]
    if not candidates:
        return None
    return rng.choices(candidates, weights=[directory_weight(e) for e in candidates], k=1)[0]


@app.route('/api/explore/directory', methods=['GET'])
@_require_explore_auth
def explore_get_directory():
    guild_ids = _get_request_explore_guild_ids(refresh=False)
    entries = get_space_directory(guild_ids)
    explore_metrics.record_street(_metrics, "directory")
    return jsonify({"spaces": entries})


@app.route('/api/explore/directory/random', methods=['GET'])
@_require_explore_auth
def explore_pick_random_space():
    """隨機拜訪：回傳挑到的空間；沒有別人的公開空間時 id 是 null。from=現在所在的空間（不會挑到）。"""
    guild_ids = _get_request_explore_guild_ids(refresh=False)
    picked = pick_random_space(get_space_directory(guild_ids), exclude=request.args.get("from"))
    explore_metrics.record_street(_metrics, "random" if picked else "random_empty")
    if not picked:
        return jsonify({"id": None})
    return jsonify({"id": picked["id"], "name": picked["name"]})


@app.route('/api/explore/season', methods=['GET'])
@_require_explore_auth
def explore_get_season():
    """現在的季節活動（沒有時是 null）：遊戲用來下雪、進大廳時提示。"""
    now = _season_time()
    return jsonify({"season": _season_payload(current_season(now), now=now)})


@app.route('/api/explore/respects', methods=['GET', 'POST'])
@_require_explore_auth
def explore_respects():
    """大草原的墓碑。GET 只看人數；POST 是按 F（每人只算一次），回傳是不是第一次按與總人數。"""
    if request.method == 'GET':
        return jsonify({"count": count_respects()})
    first, count = pay_respects(int(g.explore_user['user_id']))
    explore_metrics.record_respects(_metrics, first)
    return jsonify({"first": first, "count": count})


@app.route('/api/explore/space/<guild_id>', methods=['GET'])
@_require_explore_auth
def explore_get_space_data(guild_id: str):
    """Return the space: tiles list[{x,y,z,tile_id}], placed objects and decoration rights."""
    gid = str(guild_id)
    owner = home_owner_id(gid)
    if owner is not None:
        user = g.explore_user
        if not can_enter_home(owner, user["user_id"], user.get("instance_id")):
            return jsonify({'error': 'Forbidden'}), 403
        return jsonify(_build_home_space_payload(owner, user["user_id"]))
    if gid != 'world':
        server = get_explore_server(int(gid))
        if not server or not server.get('enabled'):
            return jsonify({'error': 'Server not enabled'}), 404

    guild_ids = _get_request_explore_guild_ids(refresh=True)
    if gid != 'world' and not _can_access_explore_server(server, gid, guild_ids):
        return jsonify({'error': 'Forbidden'}), 403

    tiles = get_space_tiles(0 if gid == 'world' else int(gid))
    if gid == 'world':
        return jsonify({
            'kind': 'world', 'tiles': tiles, 'objects': [], 'decor': None, 'notes': [], 'board': None, 'growth': None,
            'server': None, 'visits': None, 'mascot': None,
        })
    return jsonify({
        'kind': 'guild',
        'tiles': tiles,
        'objects': get_space_objects(gid),
        'decor': _build_space_decor_payload(gid, g.explore_user["user_id"], guild_ids, server),
        'notes': get_space_notes(gid, viewer_id=g.explore_user["user_id"]),
        'board': _build_space_board_payload(gid, g.explore_user["user_id"], guild_ids),
        'growth': _build_space_growth_payload(gid),
        'server': _build_space_server_payload(gid, server),
        'visits': _build_space_visits_payload(gid, g.explore_user["user_id"], guild_ids),
        'mascot': _build_space_mascot_payload(gid, g.explore_user["user_id"], guild_ids),
    })


def _build_home_space_payload(owner_id: str, user_id) -> dict:
    """個人房間的空間資料：和伺服器空間同樣的欄位，伺服器才有的部分是 None。"""
    room = home_room_id(owner_id)
    is_owner = str(owner_id) == str(user_id)
    return {
        'kind': 'home',
        'tiles': [],
        'objects': get_space_objects(room),
        'decor': {
            "member_decor": False,
            "is_member": is_owner,
            "can_decorate": is_owner,
            "can_manage": is_owner,
            "space_limit": SPACE_OBJECT_LIMIT,
            "member_limit": SPACE_MEMBER_OBJECT_LIMIT,
            "voice_board": False,
            "souvenirs": get_user_souvenirs(user_id),
        },
        'notes': get_space_notes(room, viewer_id=user_id),
        'board': _build_space_board_payload(room, user_id, set()),
        'growth': None,
        # 門牌：主人的名字（遊戲顯示成「某某的房間」）
        'server': {"name": home_owner_name(owner_id), "icon_url": None, "is_public": False},
        'visits': None,
        'mascot': None,
        'home': {"owner_id": str(owner_id), "is_owner": is_owner},
    }


@app.route('/api/explore/homes', methods=['GET'])
@_require_explore_auth
def explore_get_homes():
    """大廳的房間門：自己的房間，加上同一個 Activity 裡其他人的房間（先來的在前面）。"""
    user = g.explore_user
    uid = str(user["user_id"])
    rooms = [{"room": home_room_id(uid), "owner_id": uid, "name": str(user.get("username") or ""), "mine": True}]
    members = get_activity_members(user.get("instance_id"))
    for member in [m for m in members if m["user_id"] != uid][:ACTIVITY_HOME_LIST_LIMIT]:
        rooms.append({"room": home_room_id(member["user_id"]), "owner_id": member["user_id"], "name": member["name"], "mine": False})
    with _presence_lock:
        for entry in rooms:
            entry["inside"] = len(space_presence.get(entry["room"]) or ())
    explore_metrics.record_home(_metrics, "list")
    # shared：這次登入有確認到 Activity（沒有的話只能回自己的房間）
    return jsonify({"rooms": rooms, "shared": bool(user.get("instance_id"))})


@app.route('/api/explore/space/<guild_id>/mascot', methods=['GET'])
@_require_explore_auth
def explore_get_space_mascot(guild_id: str):
    """吉祥物卡片：打開時重讀，含今天摸過牠的人（只有成員拿得到名單）。"""
    if not str(guild_id).isdigit():
        return jsonify({'error': 'Not found'}), 404
    gid = str(guild_id)
    server = get_explore_server(int(gid))
    if not server or not server.get('enabled'):
        return jsonify({'error': 'Server not enabled'}), 404
    guild_ids = _get_request_explore_guild_ids(refresh=False)
    if not _can_access_explore_server(server, gid, guild_ids):
        return jsonify({'error': 'Forbidden'}), 403
    return jsonify(_build_space_mascot_payload(gid, g.explore_user["user_id"], guild_ids, with_petters=True))


@app.route('/api/explore/space/<guild_id>/visits', methods=['GET'])
@_require_explore_auth
def explore_get_space_visits(guild_id: str):
    """門牌卡片打開時重新讀一次「最近來過的人」。和讀空間資料的權限一樣。"""
    gid = str(guild_id)
    if not gid.isdigit():
        return jsonify({'error': 'Not found'}), 404
    server = get_explore_server(int(gid))
    if not server or not server.get('enabled'):
        return jsonify({'error': 'Server not enabled'}), 404
    guild_ids = _get_request_explore_guild_ids(refresh=False)
    if not _can_access_explore_server(server, gid, guild_ids):
        return jsonify({'error': 'Forbidden'}), 403
    return jsonify(_build_space_visits_payload(gid, g.explore_user["user_id"], guild_ids))


@app.route('/api/explore/space/<guild_id>/emojis', methods=['GET'])
@_require_explore_auth
def explore_get_space_emojis(guild_id: str):
    """掛畫可以選的表情符號與海報可以選的貼圖。只給能佈置這個空間的人。"""
    gid = str(guild_id)
    if not gid.isdigit():
        return jsonify({'error': 'Not found'}), 404
    server = get_explore_server(int(gid))
    if not server or not server.get('enabled'):
        return jsonify({'error': 'Server not enabled'}), 404
    guild_ids = _get_request_explore_guild_ids(refresh=False)
    can_decorate, _is_admin = _space_decor_access(gid, g.explore_user["user_id"], guild_ids, server)
    if not can_decorate:
        return jsonify({'error': 'Forbidden'}), 403
    guild = bot.get_guild(int(gid))
    # 路徑沿用 /emojis（舊版遊戲只讀 emojis）；貼圖海報的清單一起給
    return jsonify({'emojis': painting_emojis(guild), 'stickers': painting_stickers(guild), 'image_size': EMOJI_IMAGE_SIZE})


@app.route('/api/explore/visits/hidden', methods=['POST'])
@_require_explore_auth
def explore_set_visits_hidden():
    """不要把我列進最近來過的人：設成 true 時刪掉自己在所有空間的紀錄。"""
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload.get('hidden'), bool):
        return jsonify({'error': 'hidden must be true or false'}), 400
    try:
        hidden = set_visits_hidden(g.explore_user["user_id"], payload['hidden'])
    except sqlite3.Error:
        return jsonify({"error": "Unable to save visit preference"}), 503
    return jsonify({'hidden': hidden})


def _display_currency_name(name):
    """全域幣 token 依玩家語言顯示（Economy.display_currency）；伺服器自訂名稱原樣通過。
    賭場存下來的回應（重送用）與交易紀錄仍是原值，只有送給遊戲的這一份轉換。"""
    display = getattr(_economy_mod, "display_currency", None)
    return display(name) if callable(display) and isinstance(name, str) else name


def _casino_response(callable_):
    try:
        result = callable_()
        if isinstance(result, dict) and "currency_name" in result:
            result = {**result, "currency_name": _display_currency_name(result["currency_name"])}
        return jsonify(result)
    except CasinoError as exc:
        return jsonify({'error': exc.message, **exc.payload}), exc.status_code
    except Exception:
        logging.getLogger("runtime").exception("Explore casino request failed")
        return jsonify({'error': t("explore.err.casino_unavailable")}), 500


@app.route('/api/explore/casino/state', methods=['GET'])
@_require_explore_auth
def explore_casino_state():
    user_id = int(g.explore_user['user_id'])
    return _casino_response(lambda: default_casino_service.get_state(user_id))


@app.route('/api/explore/casino/play', methods=['POST'])
@_require_explore_auth
def explore_casino_play():
    user_id = int(g.explore_user['user_id'])
    payload = request.get_json(silent=True) or {}
    return _casino_response(lambda: default_casino_service.play(user_id, payload))


@app.route('/api/explore/casino/rounds', methods=['POST'])
@_require_explore_auth
def explore_casino_start_round():
    user_id = int(g.explore_user['user_id'])
    payload = request.get_json(silent=True) or {}
    return _casino_response(lambda: default_casino_service.start_round(user_id, payload))


@app.route('/api/explore/casino/rounds/<round_id>/actions', methods=['POST'])
@_require_explore_auth
def explore_casino_round_action(round_id: str):
    user_id = int(g.explore_user['user_id'])
    payload = request.get_json(silent=True) or {}
    return _casino_response(lambda: default_casino_service.act_round(user_id, round_id, payload))


@app.route('/api/explore/casino/lottery/tickets', methods=['POST'])
@_require_explore_auth
def explore_casino_buy_lottery_ticket():
    user_id = int(g.explore_user['user_id'])
    payload = request.get_json(silent=True) or {}
    return _casino_response(lambda: default_casino_service.buy_lottery(user_id, payload))


@app.route('/api/explore/skins', methods=['GET'])
@_require_explore_auth
def explore_get_skins():
    user_id = int(g.explore_user['user_id'])
    balance = None
    if _economy_available:
        try:
            balance = float(_economy_mod.get_global_balance(user_id))
        except Exception:
            balance = None
    return jsonify({
        'skins': get_available_skins(user_id),
        'current_skin_id': get_user_skin(user_id),
        'balance': balance,
        'currency_name': _display_currency_name(getattr(_economy_mod, 'GLOBAL_CURRENCY_NAME', t('explore.value.global_currency_fallback'))) if _economy_available else None,
    })


@app.route('/api/explore/skins/buy', methods=['POST'])
@_require_explore_auth
def explore_buy_skin():
    data = request.get_json(silent=True) or {}
    skin_id = _normalize_skin_id_for_lookup(data.get('skin_id'))
    if not skin_id:
        return jsonify({'error': 'Invalid skin_id'}), 400

    skin = _SKIN_BY_ID[skin_id]
    price = int(skin.get('price') or 0)
    user_id = int(g.explore_user['user_id'])

    if user_owns_skin(user_id, skin_id):
        return jsonify({'error': t('explore.err.skin_already_owned')}), 400
    if price <= 0:
        return jsonify({'error': t('explore.err.skin_is_free')}), 400
    if not _economy_available:
        return jsonify({'error': t('explore.err.economy_disabled')}), 503

    # Charge and grant under one lock: concurrent requests cannot double-charge, and a
    # failed grant refunds the payment instead of keeping the coins.
    with _reward_lock:
        if user_owns_skin(user_id, skin_id):
            return jsonify({'error': t('explore.err.skin_already_owned')}), 400
        success, balance_before, balance_after = _economy_mod.mutate_balance_atomic(
            _economy_mod.GLOBAL_GUILD_ID,
            user_id,
            -price,
        )
        if not success:
            return jsonify({'error': t('explore.err.insufficient_currency', price=price, balance=f'{balance_before:.0f}'), 'balance': balance_before}), 400
        try:
            add_user_owned_skin(user_id, skin_id)
            granted = user_owns_skin(user_id, skin_id)
        except Exception as exc:
            log(f"Skin grant failed for user {user_id} ({skin_id}): {exc}", level=logging.WARNING, module_name="Explore")
            granted = False
        if not granted:
            try:
                _economy_mod.mutate_balance_atomic(_economy_mod.GLOBAL_GUILD_ID, user_id, price)
            except Exception as exc:
                log(f"Skin refund failed for user {user_id} ({skin_id}): {exc}", level=logging.ERROR, module_name="Explore")
            return jsonify({'error': 'Purchase failed, payment refunded', 'balance': balance_before}), 500
    try:
        _economy_mod.log_transaction(
            _economy_mod.GLOBAL_GUILD_ID, user_id, 'explore_skin',
            -price, getattr(_economy_mod, 'GLOBAL_CURRENCY_NAME', t('explore.value.global_currency_fallback')),
            f"購買 Explore 皮膚 {_skin_name(skin, locale='zh-TW')} ({skin_id})",  # i18n: skip (stored tx data)
        )
    except Exception:
        pass
    return jsonify({
        'success': True,
        'skin_id': skin_id,
        'balance': balance_after,
    })


def _normalize_skin_id_for_lookup(skin_id) -> str | None:
    sid = str(skin_id or '').strip()
    sid = _LEGACY_SKIN_MAP.get(sid, sid)
    return sid if sid in _SKIN_BY_ID else None


@app.route('/api/explore/quests', methods=['GET'])
@_require_explore_auth
def explore_get_quests():
    user_id = int(g.explore_user['user_id'])
    payload = build_quest_state_payload(user_id)
    grant_quest_souvenirs(user_id, payload['completed'])
    payload['xp'] = get_user_xp(user_id)
    payload['level'] = get_user_level(user_id)
    return jsonify(payload)


@app.route('/api/explore/quests/complete', methods=['POST'])
@_require_explore_auth
def explore_complete_quest():
    data = request.get_json(silent=True) or {}
    quest_id = str(data.get('quest_id') or '').strip()
    if not quest_id:
        return jsonify({'error': 'Missing quest_id'}), 400

    user_id = int(g.explore_user['user_id'])
    ok, result = complete_user_quest(user_id, quest_id)
    if not ok:
        return jsonify({'error': result}), 400

    # 章節的最後一個任務：給紀念品，遊戲開著的話跳卡片
    souvenirs = grant_quest_souvenirs(user_id, result.get('completed_quests') or ())
    result['souvenirs'] = souvenirs
    if souvenirs and _user_sids(user_id):
        _fire_on_bot_loop(_notify_souvenirs(user_id, souvenirs))

    # 廣播升級事件到玩家目前所在房間
    if isinstance(result, dict) and result.get('leveled_up'):
        gid = None
        with _session_lock:
            for sess in socket_sessions.values():
                if str(sess.get('user_id')) == str(user_id) and sess.get('guild_id'):
                    gid = str(sess['guild_id'])
                    break
        if gid:
            try:
                _run_async(_broadcast_level_up(gid, str(user_id), int(result['level'])))
            except Exception:
                pass

    return jsonify({'success': True, **result})


@app.route('/api/explore/me/skin', methods=['POST'])
@_require_explore_auth
def explore_set_my_skin():
    data = request.get_json(silent=True) or {}
    skin_id = _normalize_skin_id_for_lookup(data.get('skin_id'))
    if skin_id is None:
        return jsonify({'error': 'Invalid skin_id'}), 400

    user_id = int(g.explore_user['user_id'])
    if not user_owns_skin(user_id, skin_id):
        return jsonify({'error': t('explore.err.skin_not_owned')}), 403

    set_user_skin(user_id, skin_id)
    return jsonify({'success': True, 'skin_id': skin_id})

@app.route("/api/explore/skin", methods=["GET", "POST"])
@_login_entry_guard
def explore_save_skin():
    # Similar auth check needed
    auth_header = request.headers.get('Authorization')
    uid = None

    if not auth_header:
        # Mock
        # data = request.json
        # if data.get('dev_id'):
        #     uid = int(data.get('dev_id'))
        return jsonify({"error": "Unauthorized"}), 401
    else:
        # Verify
        try:
            r = requests.get("https://discord.com/api/users/@me", headers={"Authorization": auth_header}, timeout=10)
            if r.status_code == 200:
                uid = int(r.json()['id'])
        except:
            pass

    if not uid:
        return jsonify({"error": "Unauthorized"}), 401

    skin_id = request.json.get('skin_id')
    if not skin_id:
        return jsonify({"success": True, "skin_id": get_user_skin(int(uid))})

    normalized = _normalize_skin_id_for_lookup(skin_id)
    if normalized is None or not user_owns_skin(int(uid), normalized):
        return jsonify({"error": "Invalid or unowned skin"}), 403

    set_user_skin(int(uid), normalized)
    return jsonify({"success": True, "skin_id": normalized})

ICON_FETCH_TIMEOUT_SECONDS = 5
ICON_CACHE_TTL_SECONDS = 60 * 60
ICON_CACHE_MAX_ENTRIES = 300
ICON_MAX_BYTES = 2 * 1024 * 1024
# "<guild_id>:<icon hash>" -> (expires_at, body, content_type)
_icon_cache: dict[str, tuple[float, bytes, str]] = {}
_icon_cache_lock = threading.Lock()


@app.route("/api/explore/icon/guild/<guild_id>", methods=["GET"])
def explore_guild_icon(guild_id):
    # Proxy guild icon. Unauthenticated because it is loaded as a plain image URL, so it must
    # never be able to tie up the shared WSGI worker: bounded timeout, size cap, short cache.
    try:
        guild = bot.get_guild(int(guild_id))
    except (TypeError, ValueError):
        return jsonify({"error": "Guild not found"}), 404
    if not guild:
        return jsonify({"error": "Guild not found"}), 404
    if not guild.icon:
        return jsonify({"error": "Guild has no icon"}), 404
    return _proxy_image(f"{guild.id}:{guild.icon.key}", guild.icon.url)


@app.route("/api/explore/icon/emoji/<guild_id>/<emoji_id>", methods=["GET"])
def explore_emoji_icon(guild_id, emoji_id):
    # 掛畫的圖。和伺服器圖示一樣不用登入（遊戲直接當圖片網址載入），所以只給有開探索空間的伺服器、
    # 所有人都能用的表情符號，不能拿來代理任意的圖。動畫表情符號用 PNG 取第一格。
    emoji = find_painting_emoji(guild_id, emoji_id)
    if emoji is None or not get_explore_server(int(guild_id)).get("enabled"):
        return jsonify({"error": "Emoji not found"}), 404
    url = f"https://cdn.discordapp.com/emojis/{emoji['id']}.png?size={EMOJI_IMAGE_SIZE}"
    return _proxy_image(f"emoji:{emoji['id']}", url)


@app.route("/api/explore/icon/sticker/<guild_id>/<sticker_id>", methods=["GET"])
def explore_sticker_icon(guild_id, sticker_id):
    # 海報的圖：規則和掛畫一樣（不用登入、只給有開探索空間的伺服器能貼的貼圖）。
    # 回傳縮小過的 PNG，動畫貼圖只有第一格。
    sticker = find_painting_sticker(guild_id, sticker_id)
    if sticker is None or not get_explore_server(int(guild_id)).get("enabled"):
        return jsonify({"error": "Sticker not found"}), 404
    return _proxy_image(f"sticker:{sticker['id']}", _sticker_cdn_url(sticker), shrink_to=STICKER_IMAGE_SIZE)


def _shrink_image(body: bytes, size: int) -> bytes | None:
    """縮到 size×size 以內的 PNG（動畫只取第一格，不會放大）；讀不了或太大時回傳 None。"""
    try:
        with Image.open(io.BytesIO(body)) as image:
            if image.width * image.height > STICKER_MAX_PIXELS:
                return None
            image.seek(0)
            frame = image.convert("RGBA")
        frame.thumbnail((size, size), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        frame.save(out, format="PNG", optimize=True)
        return out.getvalue()
    except Exception:
        return None


def _proxy_image(cache_key: str, url: str, *, shrink_to: int | None = None):
    """
    抓 Discord CDN 的圖並短暫快取：逾時、大小上限都有，不會卡住共用的執行緒。
    shrink_to：存進快取前先縮成這個大小以內的 PNG（CDN 不能指定大小的圖，例如貼圖）。
    """
    now = time.time()
    with _icon_cache_lock:
        cached = _icon_cache.get(cache_key)
        if cached and cached[0] > now:
            return cached[1], 200, {'Content-Type': cached[2], 'Cache-Control': f'public, max-age={ICON_CACHE_TTL_SECONDS}'}

    try:
        # stream=True 只讀了標頭；用 with 確保錯誤、過大或讀到一半時連線都會關掉
        with requests.get(url, timeout=ICON_FETCH_TIMEOUT_SECONDS, stream=True) as resp:
            if resp.status_code != 200:
                return jsonify({"error": "Upstream error"}), 502
            content_type = resp.headers.get('Content-Type', 'image/png')
            if not content_type.startswith('image/'):
                content_type = 'image/png'
            body = resp.raw.read(ICON_MAX_BYTES + 1, decode_content=True)
    except requests.RequestException:
        return jsonify({"error": "Upstream error"}), 502
    if len(body) > ICON_MAX_BYTES:
        return jsonify({"error": "Icon too large"}), 502
    if shrink_to:
        body = _shrink_image(body, shrink_to)
        if body is None:
            return jsonify({"error": "Bad image"}), 502
        content_type = "image/png"

    with _icon_cache_lock:
        if len(_icon_cache) >= ICON_CACHE_MAX_ENTRIES:
            for stale_key in [k for k, v in _icon_cache.items() if v[0] <= now]:
                del _icon_cache[stale_key]
            if len(_icon_cache) >= ICON_CACHE_MAX_ENTRIES:
                _icon_cache.clear()
        _icon_cache[cache_key] = (now + ICON_CACHE_TTL_SECONDS, body, content_type)
    return body, 200, {'Content-Type': content_type, 'Cache-Control': f'public, max-age={ICON_CACHE_TTL_SECONDS}'}


# --- Music API ---
# All three endpoints identify the target guild via the caller's voice channel (user_id from auth
# token). The user MUST be in the same voice channel as the bot; otherwise 403 is returned.

@app.route('/api/explore/music/thumbnail/<thumb_id>')
def explore_music_thumbnail(thumb_id: str):
    """
    Proxy a music thumbnail by its UUID key.
    No auth required — the opaque UUID is sufficient access control.
    Needed because Discord Activities' CSP blocks direct external image URLs.
    """
    with _thumb_lock:
        _thumb_cleanup_locked()
        entry = _thumb_by_uuid.get(str(thumb_id))

    if not entry:
        return jsonify({'error': 'Not found or expired'}), 404

    raw_url = entry.get('url')
    if not raw_url:
        return jsonify({'error': 'Not found'}), 404

    try:
        resp = requests.get(raw_url, timeout=10)
        if resp.status_code != 200:
            return jsonify({'error': 'Upstream error'}), 502

        content_type = resp.headers.get('Content-Type', 'image/jpeg')
        if not content_type.startswith('image/'):
            content_type = 'image/jpeg'

        return resp.content, 200, {
            'Content-Type': content_type,
            'Cache-Control': f'public, max-age={_THUMB_TTL}',
        }
    except Exception as e:
        log(f"Thumbnail proxy fetch failed: {e}", level=logging.WARNING, module_name="Explore")
        return jsonify({'error': 'Failed to fetch thumbnail'}), 502

def _music_resolve_caller(user_id: int):
    """
    Find the guild & player for a REST music request.
    Returns (guild, player) when the user is co-located with the bot, else (None, error_response).
    The "error_response" is a Flask response tuple ready to be returned.
    """
    guild, guild_id = _find_user_music_guild(user_id)
    if not guild:
        return None, (jsonify({'error': 'No Music Found'}), 404)
    player = guild.voice_client
    if not player:
        return None, (jsonify({'error': 'No Music Found'}), 404)
    return (guild, player), None


@app.route('/api/explore/music', methods=['GET'])
@_require_explore_auth
def explore_music_get():
    """
    GET /api/explore/music
    Looks up the caller's current voice channel (user_id from auth token).
    Returns music state, or 404 {"error": "No Music Found"} when not co-located with bot.
    """
    if not _music_available:
        return jsonify({'error': 'Music module not available'}), 503

    user_id = int(g.explore_user['user_id'])
    result, err_resp = _music_resolve_caller(user_id)
    if err_resp:
        return err_resp

    guild, _ = result
    state = _get_music_state(guild.id)
    if not state:
        return jsonify({'guild_id': str(guild.id), 'playing': False, 'available': True})
    return jsonify({**state, 'guild_id': str(guild.id), 'playing': True, 'available': True})


@app.route('/api/explore/music', methods=['PATCH'])
@_require_explore_auth
def explore_music_patch():
    """
    PATCH /api/explore/music
    Body: {"action": "next|pause|play|seek|recommend", "data": <optional>}
      - seek:      data = seconds (int)
      - recommend: data = count   (int, 1-10, default 5)
    Caller must be in the same voice channel as the bot. The music session's owner rules apply:
    non-owners get 403 for owner-only actions, and "next" from a non-owner registers a skip vote (202).
    """
    if not _music_available:
        return jsonify({'error': 'Music module not available'}), 503

    user_id = int(g.explore_user['user_id'])
    result, err_resp = _music_resolve_caller(user_id)
    if err_resp:
        return err_resp

    guild, _player = result

    payload = request.get_json(silent=True) or {}
    action = str(payload.get('action') or '').lower().strip()
    action_data = payload.get('data')

    VALID_ACTIONS = {'next', 'pause', 'play', 'seek', 'recommend'}
    if action not in VALID_ACTIONS:
        return jsonify({'error': f'Invalid action. Valid: {", ".join(sorted(VALID_ACTIONS))}'}), 400

    # 與 Discord 端相同的擁有者／投票規則，由 Music cog 判斷
    try:
        reply = _run_async(_music_api_call(guild, user_id, action, action_data), timeout=30)
    except Exception as e:
        log(f"Music PATCH action='{action}' failed: {e}", level=logging.WARNING, module_name="Explore")
        return jsonify({'error': str(e)}), 500
    if reply is None:
        return jsonify({'error': 'Music module not available'}), 503

    body, status = _music_api_payload(reply, action)
    try:
        _run_async(_emit_music_update(guild.id))
    except Exception:
        pass
    return jsonify(body), status


@app.route('/api/explore/music', methods=['DELETE'])
@_require_explore_auth
def explore_music_delete():
    """
    DELETE /api/explore/music
    Stop music and disconnect the player. Caller must be in the same voice channel as the bot
    and be the session owner, an admin, or the only listener (403 otherwise).
    """
    if not _music_available:
        return jsonify({'error': 'Music module not available'}), 503

    user_id = int(g.explore_user['user_id'])
    result, err_resp = _music_resolve_caller(user_id)
    if err_resp:
        return err_resp

    guild, _player = result

    try:
        reply = _run_async(_music_api_call(guild, user_id, "stop"), timeout=30)
    except Exception as e:
        log(f"Music DELETE failed: {e}", level=logging.WARNING, module_name="Explore")
        return jsonify({'error': str(e)}), 500
    if reply is None:
        return jsonify({'error': 'Music module not available'}), 503

    body, status = _music_api_payload(reply, "stop")
    try:
        _run_async(_emit_music_update(guild.id))
    except Exception:
        pass
    return jsonify(body), status


def _set_explore_no_store(response):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


def _serve_versioned_game_file(path: str):
    response = send_from_directory(
        EXPLORE_GAME_DIR,
        path,
        max_age=EXPLORE_IMMUTABLE_MAX_AGE,
    )
    response.headers["Cache-Control"] = (
        f"public, max-age={EXPLORE_IMMUTABLE_MAX_AGE}, immutable"
    )
    return response


@app.route("/explore/build/<build_id>/")
def serve_versioned_game_index(build_id):
    if build_id != EXPLORE_BUILD_ID:
        return _set_explore_no_store(app.response_class(status=404))
    return _serve_versioned_game_file("index.html")


@app.route("/explore/build/<build_id>/<path:path>")
def serve_versioned_game_files(build_id, path):
    if build_id != EXPLORE_BUILD_ID:
        return _set_explore_no_store(app.response_class(status=404))
    return _serve_versioned_game_file(path)


@app.route("/explore/<path:path>")
def serve_game_files(path):
    # Compatibility for an old cached index. Always return a fresh response so
    # it can transition to the commit-versioned URL without a stale 304.
    response = send_from_directory(
        EXPLORE_GAME_DIR,
        path,
        conditional=False,
        etag=False,
        max_age=0,
    )
    return _set_explore_no_store(response)


_HTML_HEAD_OPEN = re.compile(rb"<head(?:\s[^>]*)?>", re.IGNORECASE)


def _explore_entry_page() -> bytes | None:
    """index.html with a relative <base> pointing at the versioned build, or None without <head>."""
    with open(os.path.join(EXPLORE_GAME_DIR, "index.html"), "rb") as fh:
        page = fh.read()
    head = _HTML_HEAD_OPEN.search(page)
    if head is None:
        return None
    # EXPLORE_BUILD_ID is a commit hash or "runtime-<hex>", so it needs no escaping.
    base = f'<base href="build/{EXPLORE_BUILD_ID}/">'.encode("ascii")
    return page[:head.end()] + base + page[head.end():]


@app.route("/explore/")
def serve_game_index():
    # Discord's Activity proxy follows redirects itself and keeps the iframe at "/", so a
    # redirect to build/<id>/ never reaches the browser and every relative asset URL resolves
    # against "/", landing on the uncached compatibility route above. Serve the entry page
    # here instead, with a relative <base> so assets resolve to build/<id>/ both under "/"
    # (Discord) and under "/explore/" (opened directly). Absolute paths such as /api/... and
    # /socket.io are not affected by <base>.
    if request.method == "GET":
        _metrics_launch()
    try:
        page = _explore_entry_page()
    except FileNotFoundError:
        return _set_explore_no_store(app.response_class(status=404))
    if page is None:
        log("Explore index.html has no <head>; falling back to the build redirect",
            level=logging.WARNING, module_name="Explore")
        return _set_explore_no_store(redirect(f"build/{EXPLORE_BUILD_ID}/", code=302))
    return _set_explore_no_store(app.response_class(page, mimetype="text/html"))

# --- Socket.IO Events (ASGI) ---


@sio.event
async def connect(sid, environ, auth):
    _cleanup_auth_tokens()

    token = None
    if isinstance(auth, dict):
        token = auth.get("token") or auth.get("auth_token")
    if not token:
        token = _parse_token_from_query(environ)
    if not token:
        return False

    token = str(token).strip()
    with _auth_lock:
        entry = auth_tokens.get(token)
    if not entry:
        return False

    platform = explore_metrics.normalize_platform(auth.get("platform") if isinstance(auth, dict) else None)
    connected_at = time.time()
    with _session_lock:
        socket_sessions[sid] = {
            "user_id": str(entry["user_id"]),
            "username": entry.get("username", "Unknown"),
            "guild_id": None,
            "music_guild_id": None,
            "auth_token": token,
            "guild_ids": [str(x) for x in (entry.get("guild_ids") or [])],
            "instance_id": entry.get("instance_id"),
            "platform": platform,
            "connected_at": connected_at,
        }
    try:
        asyncio.get_running_loop().run_in_executor(
            None, _metrics_session_start, int(entry["user_id"]), platform, connected_at,
        )
    except Exception:
        pass
    _ensure_background_tasks()
    log(f"User {entry.get('username','Unknown')} ({entry['user_id']}) connected (sid={sid})", module_name="Explore")


@sio.event
async def disconnect(sid):
    with _session_lock:
        sess = socket_sessions.pop(sid, None)

    if not sess:
        return

    _metrics_session_end(sess)

    gid = sess.get("guild_id")
    uid = sess.get("user_id")
    if gid and uid:
        removed = _remove_user_from_space(str(gid), str(uid))
        if removed:
            await sio.emit("user_left", {"guild_id": str(gid), "user_id": str(uid)}, room=str(gid), skip_sid=sid)
            await _touch_visit_later(gid, uid)
        log(f"User {sess.get('username','Unknown')} ({uid}) disconnected (sid={sid})", module_name="Explore")


def _begin_navigation(sess, target):
    # Stamp the intent before the first await. Slow membership lookups run in
    # parallel, but only the latest intent may commit a room transition.
    sess["navigation"] = sess.get("navigation", 0) + 1
    sess["join_target"] = target
    if "navigation_lock" not in sess:
        sess["navigation_lock"] = asyncio.Lock()
    return sess["navigation"]


def _current_navigation(sid, sess, revision):
    return _get_socket_session(sid) is sess and sess["navigation"] == revision


@sio.on("join")
async def on_join(sid, data=None):
    sess = _get_socket_session(sid)
    if not sess:
        await sio.emit("error", {"message": "Unauthorized"}, to=sid)
        return

    payload = data or {}
    guild_id = str(payload.get("guild_id") or "world")
    revision = _begin_navigation(sess, guild_id)
    try:
        await _prepare_join(sid, sess, revision, guild_id, payload)
    finally:
        if sess.get("navigation") == revision:
            sess["join_target"] = None


async def _prepare_join(sid, sess, revision, guild_id, payload):
    home_owner = home_owner_id(guild_id)
    allowed: set = set()
    if home_owner is not None:
        # 個人房間：主人，或和主人在同一個 Activity 裡的人（登入時向 Discord 確認過）
        can_enter = await asyncio.to_thread(can_enter_home, home_owner, sess["user_id"], sess.get("instance_id"))
        if not _current_navigation(sid, sess, revision):
            return
        if not can_enter:
            await sio.emit("error", {"message": "Forbidden", "guild_id": guild_id}, to=sid)
            return
    elif guild_id != "world":
        try:
            server = get_explore_server(int(guild_id))
        except Exception:
            server = None
        if not server or not server.get("enabled"):
            await sio.emit("error", {"message": "Server not enabled", "guild_id": guild_id}, to=sid)
            return

        # Refreshing membership calls the Discord API with a blocking HTTP client; run it in a
        # worker thread so one slow request cannot freeze the bot's event loop.
        allowed, verified = await asyncio.to_thread(_refresh_socket_membership, sid)
        if not _current_navigation(sid, sess, revision):
            return
        if not verified and (server.get("require_join") or not server.get("is_public")):
            # 查不到最新的伺服器清單時，舊清單可能已經過時（例如已經退出伺服器）。
            # 受限的空間改由 bot 查成員；還是查不出來就不放行。
            is_member, _member = await _lookup_guild_member(guild_id, sess["user_id"])
            if not _current_navigation(sid, sess, revision):
                return
            if is_member is None:
                await sio.emit("error", {"message": "Forbidden", "guild_id": guild_id}, to=sid)
                return
            allowed = (allowed | {guild_id}) if is_member else (allowed - {guild_id})
        if str(guild_id) not in allowed and server.get("require_join"):
            await sio.emit(
                "error",
                {
                    "message": "Membership required",
                    "guild_id": guild_id,
                    "invite_link": server.get("invite_link"),
                },
                to=sid,
            )
            return
        if str(guild_id) not in allowed and not server.get("is_public"):
            await sio.emit("error", {"message": "Forbidden", "guild_id": guild_id}, to=sid)
            return
        if str(guild_id) in allowed and _get_chat_bridge_channel(guild_id) is not None:
            # 有橋接頻道時先把成員放進快取：之後每則橋接訊息都用快取算玩家在頻道的權限
            await _lookup_guild_member(guild_id, sess["user_id"])
            if not _current_navigation(sid, sess, revision):
                return

    async with sess["navigation_lock"]:
        if not _current_navigation(sid, sess, revision):
            return
        if not await _commit_join(sid, sess, revision, guild_id, payload, home_owner, allowed):
            return

    # Don't delay the next navigation on optional music/voice synchronization.
    if _current_navigation(sid, sess, revision):
        await _sync_space_music(guild_id, sid=sid, force=True)
    if _current_navigation(sid, sess, revision):
        await _sync_space_voice_safely(guild_id, sid=sid, force=True)


async def _commit_join(sid, sess, revision, guild_id, payload, home_owner, allowed):
    map_id = _parse_optional_int(payload.get("map_id"))
    x = _parse_optional_int(payload.get("x"))
    y = _parse_optional_int(payload.get("y"))
    direction = _parse_optional_int(payload.get("direction"))
    move_speed = payload.get("moveSpeed")
    move_frequency = payload.get("moveFrequency")
    uid = sess["user_id"]
    username = sess.get("username", "Unknown")
    skin_id = get_user_skin(int(uid))
    level = get_user_level(int(uid))
    previous_guild_id = str(sess.get("guild_id")) if sess.get("guild_id") else None

    if previous_guild_id and previous_guild_id != guild_id:
        await sio.leave_room(sid, previous_guild_id)
        with _session_lock:
            if socket_sessions.get(sid) is not sess or sess.get("guild_id") != previous_guild_id:
                return
            _metrics_switch_map(sess, None)
            sess["guild_id"] = None
        if _remove_user_from_space(previous_guild_id, uid):
            await sio.emit("user_left", {"guild_id": previous_guild_id, "user_id": uid}, room=previous_guild_id, skip_sid=sid)
            await _touch_visit_later(previous_guild_id, uid)

    if not _current_navigation(sid, sess, revision):
        return
    await sio.enter_room(sid, guild_id)
    if not _current_navigation(sid, sess, revision):
        if previous_guild_id != guild_id and _get_socket_session(sid) is sess:
            await sio.leave_room(sid, guild_id)
        return
    with _session_lock, _presence_lock:
        if socket_sessions.get(sid) is not sess:
            return  # disconnected or left while enter_room was in flight
        sess["guild_id"] = guild_id
        _metrics_switch_map(sess, map_id)
        space_presence.setdefault(guild_id, set()).add(uid)
        players = space_players.setdefault(guild_id, {})
        previous_state = players.get(uid, {})
        players[uid] = {
            "user_id": uid,
            "name": username,
            "skin_id": skin_id,
            "level": level,
            "map_id": map_id,
            "x": x if x is not None else previous_state.get("x", 0),
            "y": y if y is not None else previous_state.get("y", 0),
            "direction": direction if direction is not None else previous_state.get("direction", 2),
            "moveSpeed": move_speed if move_speed is not None else previous_state.get("moveSpeed"),
            "moveFrequency": move_frequency if move_frequency is not None else previous_state.get("moveFrequency"),
            "seat": None,  # 重新加入房間一律是站著的
            "status": None,  # 狀態文字；遊戲收到 joined 後會再送一次
            "active_at": time.time(),  # 共同成長用來判斷閒置；只在記憶體
            # 是不是這個伺服器的成員：狀態訊息只列成員的名字。只在伺服器裡用，不送給其他玩家
            "member": guild_id != "world" and str(guild_id) in allowed,
        }
        snapshot_players = [
            {key: value for key, value in p.items() if key not in _PLAYER_PRIVATE_FIELDS}
            for p in players.values()
        ]
        # Copy under the lock: a concurrent disconnect may delete players[uid] during the awaits below.
        me = dict(players[uid])

    # Count a navigation once even if transport reconnects with a new sid.
    visit_id = payload.get("visit_id")
    first_visit = _metrics.remember_visit(visit_id)
    sess["metrics_visit_id"] = visit_id if isinstance(visit_id, str) and len(visit_id) <= 64 else None
    if first_visit and previous_guild_id != guild_id:
        if home_owner is not None:
            explore_metrics.record_home(_metrics, "enter_own" if str(uid) == home_owner else "enter_other")
        elif guild_id != "world" and guild_id not in allowed:
            explore_metrics.record_street(_metrics, "visit_other")

    await sio.emit("joined", {"guild_id": guild_id, "user_id": uid, "name": username, "skin_id": skin_id, "level": level, "map_id": map_id}, to=sid)
    await sio.emit("room_state", {"guild_id": guild_id, "players": snapshot_players}, to=sid)
    await sio.emit(
        "user_joined",
        {
            "guild_id": guild_id,
            "user_id": uid,
            "name": username,
            "skin_id": skin_id,
            "level": level,
            "map_id": map_id,
            "x": me.get("x", 0),
            "y": me.get("y", 0),
            "direction": me.get("direction", 2),
            "moveSpeed": me.get("moveSpeed"),
            "moveFrequency": me.get("moveFrequency"),
        },
        room=guild_id,
        skip_sid=sid,
    )

    # 加入房間後補發聊天歷史(只給自己)；從 Discord 來的訊息要看玩家在橋接頻道的權限
    history = _visible_chat_history(guild_id, uid)
    # An empty list also clears messages that are no longer visible after reconnect.
    await sio.emit("chat_history", {"guild_id": guild_id, "messages": history}, to=sid)

    if home_owner is None and guild_id != "world":
        # 最近來過的人：成員記名字，其他伺服器的訪客只記有來過（選擇不被列出的人不記）
        try:
            await asyncio.to_thread(record_space_visit, guild_id, uid, username, str(guild_id) in allowed)
        except Exception as exc:
            log(f"Explore visit record failed: {exc}", level=logging.WARNING, module_name="Explore")
        # 第一次去別的伺服器作客：旅人路標（已經有了就什麼都不做）
        if str(guild_id) not in allowed:
            await _award_souvenir(uid, SOUVENIR_TRAVELER)
    return True


@sio.on("leave")
async def on_leave(sid, data=None):
    sess = _get_socket_session(sid)
    if not sess:
        await sio.emit("error", {"message": "Unauthorized"}, to=sid)
        return

    target = (data or {}).get("guild_id")
    if target and str(target) != (sess.get("join_target") or sess.get("guild_id")):
        # A leave for the previously displayed room cannot cancel a newer join.
        return
    revision = _begin_navigation(sess, None)
    async with sess["navigation_lock"]:
        if not _current_navigation(sid, sess, revision):
            return
        guild_id = _socket_room(sess)
        if not guild_id or (target and str(target) != guild_id):
            return
        uid = sess.get("user_id")
        await sio.leave_room(sid, guild_id)
        with _session_lock:
            if socket_sessions.get(sid) is not sess or sess.get("guild_id") != guild_id:
                return
            _metrics_switch_map(sess, None)
            sess["guild_id"] = None
        removed = _remove_user_from_space(guild_id, str(uid))
        await sio.emit("left", {"guild_id": guild_id, "user_id": uid}, to=sid)
        if removed:
            await sio.emit("user_left", {"guild_id": guild_id, "user_id": uid}, room=guild_id, skip_sid=sid)
            await _touch_visit_later(guild_id, uid)


# Largest RMMZ map is 256x256; anything far outside is a broken or hostile client.
MOVE_COORD_LIMIT = 1024


@sio.on("move")
async def on_move(sid, data=None):
    sess = _get_socket_session(sid)
    if not sess:
        await sio.emit("error", {"message": "Unauthorized"}, to=sid)
        return

    payload = data or {}
    guild_id = _socket_room(sess)
    if not guild_id:
        return  # not in a room yet; on_join is the only way in
    map_id = _parse_optional_int(payload.get("map_id"))
    x = payload.get("x")
    y = payload.get("y")
    direction = payload.get("direction")
    moveSpeed = payload.get("moveSpeed")
    moveFrequency = payload.get("moveFrequency")
    if x is None or y is None:
        return

    try:
        ix = int(x)
        iy = int(y)
        idir = int(direction) if direction is not None else None
    except Exception:
        return
    if not (-MOVE_COORD_LIMIT <= ix <= MOVE_COORD_LIMIT and -MOVE_COORD_LIMIT <= iy <= MOVE_COORD_LIMIT):
        return

    with _session_lock:
        _metrics_switch_map(socket_sessions.get(sid), map_id)

    with _presence_lock:
        players = space_players.setdefault(guild_id, {})
        existing = players.get(sess["user_id"]) or {
            "user_id": sess["user_id"],
            "name": sess.get("username", "Unknown"),
            "skin_id": get_user_skin(int(sess["user_id"])),
        }
        existing["x"] = ix
        existing["y"] = iy
        existing["map_id"] = map_id
        if idir is not None:
            existing["direction"] = idir
        if moveSpeed is not None:
            existing["moveSpeed"] = moveSpeed
        if moveFrequency is not None:
            existing["moveFrequency"] = moveFrequency
        seat = existing.get("seat")
        if seat and (seat["x"], seat["y"]) != (ix, iy):
            existing["seat"] = None  # 走開就不算坐著了
        existing["active_at"] = time.time()
        players[sess["user_id"]] = existing

    out = {"guild_id": guild_id, "user_id": sess["user_id"], "map_id": map_id, "x": ix, "y": iy, "moveSpeed": moveSpeed, "moveFrequency": moveFrequency}
    if idir is not None:
        out["direction"] = idir

    await sio.emit("user_moved", out, room=guild_id, skip_sid=sid)


@sio.on("edit_map")
async def on_edit_map(sid, data=None):
    sess = _get_socket_session(sid)
    if not sess:
        await sio.emit("error", {"message": "Unauthorized"}, to=sid)
        return

    payload = data or {}
    guild_id = _socket_room(sess)
    if not guild_id:
        return
    x = payload.get("x")
    y = payload.get("y")
    z = payload.get("z", 0)
    tile_id = payload.get("tile_id")
    if x is None or y is None or tile_id is None:
        return
    try:
        ix, iy, iz = int(x), int(y), int(z)
    except (TypeError, ValueError):
        return
    if not (0 <= ix <= MOVE_COORD_LIMIT and 0 <= iy <= MOVE_COORD_LIMIT and 0 <= iz <= 8) or len(str(tile_id)) > 32:
        return

    # Only guild admins (manage_guild/administrator) may edit; world map is bot-owner only.
    if not _is_explore_guild_admin(guild_id, sess["user_id"]):
        await sio.emit("error", {"message": "Edit permission denied", "guild_id": guild_id}, to=sid)
        return

    set_space_tile(0 if guild_id == "world" else int(guild_id), ix, iy, iz, str(tile_id))

    await sio.emit(
        "map_edited",
        {"guild_id": guild_id, "x": ix, "y": iy, "z": iz, "tile_id": str(tile_id)},
        room=guild_id,
        skip_sid=sid,
    )


_room_updates = WeakValueDictionary()


def _ordered_room_event(scope):
    """Keep related DB changes, in-memory state and socket broadcasts in the same order."""
    def decorate(handler):
        @wraps(handler)
        async def ordered(sid, data=None):
            room = _socket_room(_get_socket_session(sid))
            if not room:
                return await handler(sid, data)
            if isinstance(data, dict) and "guild_id" in data and str(data["guild_id"]) != room:
                return
            async with _room_updates.setdefault((scope, room), asyncio.Lock()):
                if _socket_room(_get_socket_session(sid)) != room:
                    return
                return await handler(sid, data)
        return ordered
    return decorate


def _request_fields(data) -> dict:
    """Optional UI correlation ID; legacy clients keep the previous event shape."""
    value = data.get("request_id") if isinstance(data, dict) else None
    return {"request_id": value} if isinstance(value, str) and 0 < len(value) <= 64 else {}


async def _decor_context(sid):
    """佈置事件共用：回傳 (session, guild_id, server)；不在可佈置的空間裡則回傳 None。"""
    sess = _get_socket_session(sid)
    if not sess:
        await sio.emit("error", {"message": "Unauthorized"}, to=sid)
        return None
    guild_id = _socket_room(sess)
    if not guild_id or guild_id == "world":
        return None
    owner = home_owner_id(guild_id)
    if owner is not None:
        # 個人房間：進房間時已經檢查過能不能進；誰能佈置由 _space_decor_access 判斷
        return sess, guild_id, {"enabled": True, "home_owner": owner}
    try:
        server = get_explore_server(int(guild_id))
    except Exception:
        server = None
    if not server or not server.get("enabled"):
        return None
    return sess, guild_id, server


async def _emit_decor_error(sid, guild_id: str, code: str) -> None:
    # 不用 "error" 事件：遊戲收到 Forbidden 會把玩家送回大廳
    await sio.emit("decor_error", {"guild_id": guild_id, "code": code}, to=sid)


@sio.on("object_place")
@_ordered_room_event("seating")
async def on_object_place(sid, data=None):
    ctx = await _decor_context(sid)
    if not ctx:
        return
    sess, guild_id, server = ctx
    payload = data if isinstance(data, dict) else {}
    item_id = str(payload.get("item_id") or "")[:64]
    try:
        ix, iy = int(payload.get("x")), int(payload.get("y"))
    except (TypeError, ValueError):
        return

    can_decorate, is_admin = _space_decor_access(guild_id, sess["user_id"], set(sess.get("guild_ids") or []), server)
    if not can_decorate:
        await _emit_decor_error(sid, guild_id, "forbidden")
        return
    emoji = sticker = None
    item = _get_furniture_catalog().get(item_id)
    if item and is_home_room(guild_id) and not home_allows_item(item):
        await _emit_decor_error(sid, guild_id, "guild_only")
        return
    if item and item.get("emoji"):
        # 掛畫：一定要是這個伺服器所有人都能用的表情符號
        emoji = find_painting_emoji(guild_id, payload.get("emoji_id"))
        if emoji is None:
            await _emit_decor_error(sid, guild_id, "unknown_emoji")
            return
    elif item and item.get("sticker"):
        # 貼圖海報：一定要是這個伺服器能用、遊戲畫得出來的貼圖；名字用伺服器上的
        found = find_painting_sticker(guild_id, payload.get("sticker_id"))
        if found is None:
            await _emit_decor_error(sid, guild_id, "unknown_sticker")
            return
        sticker = {"id": found["id"], "name": found["name"]}
    try:
        placed = await asyncio.to_thread(
            place_space_object, guild_id, sess["user_id"], item_id, ix, iy,
            is_admin=is_admin, emoji=emoji, sticker=sticker,
        )
    except SpaceObjectError as exc:
        await _emit_decor_error(sid, guild_id, exc.code)
        return
    _mark_space_active(guild_id, sess["user_id"])
    await sio.emit("object_placed", {"guild_id": guild_id, "object": placed}, room=guild_id)
    if item and item.get("souvenir"):
        explore_metrics.record_souvenir(_metrics, item["id"], "placed")
    if item and item.get("voice"):
        # 剛擺好的語音看板：房間裡每個人馬上拿到內容（之前沒有看板時什麼都沒送）
        await _sync_space_voice_safely(guild_id, force=True)


@sio.on("object_move")
@_ordered_room_event("seating")
async def on_object_move(sid, data=None):
    """移動已經擺好的物件：要能佈置，而且是管理員或自己放的。坐在上面的人會站起來。"""
    ctx = await _decor_context(sid)
    if not ctx:
        return
    sess, guild_id, server = ctx
    payload = data if isinstance(data, dict) else {}
    try:
        object_id, ix, iy = int(payload.get("id")), int(payload.get("x")), int(payload.get("y"))
    except (TypeError, ValueError):
        return

    can_decorate, is_admin = _space_decor_access(guild_id, sess["user_id"], set(sess.get("guild_ids") or []), server)
    if not can_decorate:
        await _emit_decor_error(sid, guild_id, "forbidden")
        return
    try:
        before, after = await asyncio.to_thread(
            move_space_object, guild_id, sess["user_id"], object_id, ix, iy, is_admin=is_admin
        )
    except SpaceObjectError as exc:
        await _emit_decor_error(sid, guild_id, exc.code)
        return
    _mark_space_active(guild_id, sess["user_id"])
    try:
        await sio.emit("object_moved", {"guild_id": guild_id, "object": after}, room=guild_id)
    finally:
        if (before["x"], before["y"]) != (after["x"], after["y"]):
            await _release_seats(guild_id, before)


@sio.on("object_remove")
@_ordered_room_event("seating")
async def on_object_remove(sid, data=None):
    ctx = await _decor_context(sid)
    if not ctx:
        return
    sess, guild_id, _server = ctx
    payload = data if isinstance(data, dict) else {}
    try:
        object_id = int(payload.get("id"))
    except (TypeError, ValueError):
        return

    # 自己放的東西即使之後被關掉成員佈置，也還是可以收回
    is_admin = _space_is_admin(guild_id, sess["user_id"])
    try:
        removed = await asyncio.to_thread(remove_space_object, guild_id, sess["user_id"], object_id, is_admin=is_admin)
    except SpaceObjectError as exc:
        await _emit_decor_error(sid, guild_id, exc.code)
        return
    _mark_space_active(guild_id, sess["user_id"])
    try:
        await sio.emit("object_removed", {"guild_id": guild_id, "id": object_id}, room=guild_id)
    finally:
        await _release_seats(guild_id, removed)


async def _release_seats(guild_id: str, obj: dict) -> None:
    """家具被收走或搬走時，坐在上面（obj 原本的位置）的人改成站在原地。"""
    item = _get_furniture_catalog().get(obj["item_id"])
    cells = _seat_cells(item, obj["x"], obj["y"]) if item else set()
    if not cells:
        return
    stood = []
    with _presence_lock:
        for uid, player in (space_players.get(guild_id) or {}).items():
            seat = player.get("seat")
            if seat and (seat["x"], seat["y"]) in cells:
                player["seat"] = None
                stood.append({
                    "guild_id": guild_id,
                    "user_id": uid,
                    "x": player.get("x"),
                    "y": player.get("y"),
                    "direction": player.get("direction", 2),
                })
    for payload in stood:
        await sio.emit("user_stood", payload, room=guild_id)


# 坐下時要站在座位旁邊；多留一格給位置同步的延遲
SEAT_REACH = 2
SEAT_DIRECTION = 2  # 坐下後面向下方


async def _emit_seat_error(sid, guild_id: str, code: str) -> None:
    await sio.emit("seat_error", {"guild_id": guild_id, "code": code}, to=sid)


@sio.on("seat_take")
@_ordered_room_event("seating")
async def on_seat_take(sid, data=None):
    """坐上家具。誰坐在哪裡由伺服器決定，同一格只能坐一個人；訪客也可以坐。"""
    ctx = await _decor_context(sid)
    if not ctx:
        return
    sess, guild_id, _server = ctx
    payload = data if isinstance(data, dict) else {}
    try:
        ix, iy = int(payload.get("x")), int(payload.get("y"))
    except (TypeError, ValueError):
        return
    if not await asyncio.to_thread(find_space_seat, guild_id, ix, iy):
        await _emit_seat_error(sid, guild_id, "not_a_seat")
        return

    uid = sess["user_id"]
    code = None
    with _presence_lock:
        players = space_players.get(guild_id) or {}
        me = players.get(uid)
        if me is None:
            code = "not_in_room"
        elif abs(int(me.get("x") or 0) - ix) + abs(int(me.get("y") or 0) - iy) > SEAT_REACH:
            code = "too_far"
        elif any(p.get("seat") == {"x": ix, "y": iy} for other, p in players.items() if other != uid):
            code = "occupied"
        else:
            me.update({"seat": {"x": ix, "y": iy}, "x": ix, "y": iy, "direction": SEAT_DIRECTION, "active_at": time.time()})
    if code:
        await _emit_seat_error(sid, guild_id, code)
        return
    # 也送給自己：用戶端等伺服器確認才坐下，兩個人搶同一個位子時不會兩邊都以為自己坐到了
    await sio.emit(
        "user_seated",
        {"guild_id": guild_id, "user_id": uid, "x": ix, "y": iy, "direction": SEAT_DIRECTION},
        room=guild_id,
    )


@sio.on("seat_leave")
@_ordered_room_event("seating")
async def on_seat_leave(sid, data=None):
    """起身，站到用戶端選好的旁邊格子。"""
    sess = _get_socket_session(sid)
    if not sess:
        return
    guild_id = _socket_room(sess)
    if not guild_id:
        return
    payload = data if isinstance(data, dict) else {}
    try:
        ix, iy = int(payload.get("x")), int(payload.get("y"))
    except (TypeError, ValueError):
        return
    if not (-MOVE_COORD_LIMIT <= ix <= MOVE_COORD_LIMIT and -MOVE_COORD_LIMIT <= iy <= MOVE_COORD_LIMIT):
        return
    direction = _parse_optional_int(payload.get("direction"))
    uid = sess["user_id"]
    with _presence_lock:
        me = (space_players.get(guild_id) or {}).get(uid)
        if not me or not me.get("seat"):
            return
        me.update({"seat": None, "x": ix, "y": iy})
        if direction is not None:
            me["direction"] = direction
        out_direction = me.get("direction", SEAT_DIRECTION)
    await sio.emit(
        "user_stood",
        {"guild_id": guild_id, "user_id": uid, "x": ix, "y": iy, "direction": out_direction},
        room=guild_id,
        skip_sid=sid,
    )


@sio.on("decor_settings")
async def on_decor_settings(sid, data=None):
    ctx = await _decor_context(sid)
    if not ctx:
        return
    sess, guild_id, _server = ctx
    if not _is_explore_guild_admin(guild_id, sess["user_id"]):
        await _emit_decor_error(sid, guild_id, "forbidden")
        return
    payload = data if isinstance(data, dict) else {}
    # 只改有送來的設定（舊版遊戲只送 member_decor；語音看板的卡片只送 voice_board）
    changes = {key: bool(payload[key]) for key in ("member_decor", "voice_board") if key in payload}
    if not changes:
        return
    saved = await asyncio.to_thread(_update_explore_server_config, int(guild_id), **changes)
    await sio.emit(
        "space_settings",
        {"guild_id": guild_id, "member_decor": bool(saved.get("member_decor")), "voice_board": bool(saved.get("voice_board", True))},
        room=guild_id,
    )
    if "voice_board" in changes:
        await _sync_space_voice_safely(guild_id, force=True)


async def _emit_note_error(sid, guild_id: str, code: str, data=None) -> None:
    await sio.emit("note_error", {"guild_id": guild_id, "code": code, **_request_fields(data)}, to=sid)


def _note_bridge_allowed(guild_id: str, user_id) -> bool:
    channel = _get_chat_bridge_channel(guild_id)
    return channel is not None and _bridge_rights(channel, user_id)[1]


async def _forward_note_to_discord(guild_id: str, note: dict) -> None:
    """新留言轉貼到橋接頻道（單向：Discord 上的訊息不會變成留言）。只轉貼能在頻道發言的人的留言。"""
    channel = _get_chat_bridge_channel(guild_id)
    if channel is None or not _bridge_rights(channel, note.get("user_id"))[1]:
        return
    channel_id = channel.id
    try:
        message = await channel.send(
            f"📌 **{note['name']}**: {note['text']}",
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except (discord.Forbidden, discord.HTTPException) as e:
        log(f"Note bridge send failed for guild {guild_id}: {e}", level=logging.WARNING, module_name="Explore")
        return
    if not await asyncio.to_thread(_set_note_discord_copy, note["id"], channel_id, message.id):
        await _delete_note_discord_copy(channel_id, message.id)


async def _delete_note_discord_copy(channel_id, message_id) -> None:
    if not channel_id or not message_id:
        return
    channel = bot.get_channel(int(channel_id))
    if channel is None:
        return
    try:
        await channel.get_partial_message(int(message_id)).delete()
    except discord.NotFound:
        pass
    except (discord.Forbidden, discord.HTTPException) as e:
        log(f"Note bridge delete failed for channel {channel_id}: {e}", level=logging.WARNING, module_name="Explore")


@sio.on("note_post")
async def on_note_post(sid, data=None):
    """在空間的留言簿留言。伺服器成員才能留言，公開空間的訪客只能看。"""
    ctx = await _decor_context(sid)
    if not ctx:
        return
    sess, guild_id, _server = ctx
    payload = data if isinstance(data, dict) else {}
    if str(payload.get("guild_id", guild_id)) != guild_id:
        return
    text = str(payload.get("text") or "").strip()
    if not text:
        return
    uid = sess["user_id"]
    guild_ids = set(sess.get("guild_ids") or [])
    home = is_home_room(guild_id)  # 個人房間：進得來的人都能留言
    if not (home or _is_explore_server_member(guild_id, guild_ids) or _is_explore_guild_admin(guild_id, uid)):
        await _emit_note_error(sid, guild_id, "forbidden", payload)
        return
    try:
        note = await asyncio.to_thread(post_space_note, guild_id, uid, sess.get("username", "Unknown"), text)
    except SpaceObjectError as exc:
        await _emit_note_error(sid, guild_id, exc.code, payload)
        return
    _mark_space_active(guild_id, uid)
    await sio.emit("note_posted", {"guild_id": guild_id, "note": note, **_request_fields(payload)}, room=guild_id)
    if not home:
        await _forward_note_to_discord(guild_id, note)


@sio.on("note_remove")
async def on_note_remove(sid, data=None):
    ctx = await _decor_context(sid)
    if not ctx:
        return
    sess, guild_id, _server = ctx
    payload = data if isinstance(data, dict) else {}
    try:
        note_id = int(payload.get("id"))
    except (TypeError, ValueError):
        return
    is_admin = _space_is_admin(guild_id, sess["user_id"])
    try:
        removed = await asyncio.to_thread(remove_space_note, guild_id, sess["user_id"], note_id, is_admin=is_admin)
    except SpaceObjectError as exc:
        await _emit_note_error(sid, guild_id, exc.code)
        return
    await sio.emit("note_removed", {"guild_id": guild_id, "id": note_id}, room=guild_id)
    await _delete_note_discord_copy(removed["discord_channel_id"], removed["discord_message_id"])


@sio.on("skin_change")
async def on_skin_change(sid, data=None):
    sess = _get_socket_session(sid)
    if not sess:
        await sio.emit("error", {"message": "Unauthorized"}, to=sid)
        return

    payload = data or {}
    skin_id = _normalize_skin_id_for_lookup(payload.get("skin_id"))
    if skin_id is None:
        return

    uid = int(sess["user_id"])
    if not user_owns_skin(uid, skin_id):
        with i18n.use_locale(i18n.resolve_locale(user_id=uid)):
            await sio.emit("error", {"message": t("explore.err.skin_not_owned")}, to=sid)
        return
    set_user_skin(uid, str(skin_id))
    guild_id = _socket_room(sess)
    if not guild_id:
        return  # skin is saved; nobody to broadcast to until the socket joins a room
    map_id = _parse_optional_int(payload.get("map_id"))

    with _presence_lock:
        players = space_players.setdefault(guild_id, {})
        existing = players.get(str(uid)) or {
            "user_id": str(uid),
            "name": sess.get("username", "Unknown"),
            "x": 0,
            "y": 0,
        }
        existing["skin_id"] = str(skin_id)
        existing["map_id"] = map_id
        players[str(uid)] = existing

    await sio.emit(
        "skin_changed",
        {"guild_id": guild_id, "user_id": str(uid), "skin_id": str(skin_id), "map_id": map_id},
        room=guild_id,
        skip_sid=sid,
    )


@sio.on("emote")
async def on_emote(sid, data=None):
    """表情氣泡:balloon_id 1-15(RMMZ 內建),廣播到同房間。"""
    sess = _get_socket_session(sid)
    if not sess:
        await sio.emit("error", {"message": "Unauthorized"}, to=sid)
        return

    payload = data or {}
    guild_id = _socket_room(sess)
    if not guild_id:
        return
    map_id = _parse_optional_int(payload.get("map_id"))
    try:
        balloon_id = int(payload.get("balloon_id"))
    except (TypeError, ValueError):
        return
    if not (1 <= balloon_id <= 15):
        return

    uid = str(sess["user_id"])

    # 表情限速(共用 XP 冷卻表,同時當 rate limit 用)
    now = time.time()
    with _xp_lock:
        per_user = _xp_cooldowns.setdefault(uid, {})
        if now - per_user.get("emote_rate", 0.0) < 1.5:
            return
        per_user["emote_rate"] = now

    _mark_space_active(guild_id, uid, now)
    await asyncio.to_thread(add_user_xp, int(uid), EMOTE_XP_AMOUNT, source="emote", cooldown=EMOTE_XP_COOLDOWN_SECONDS)

    await sio.emit(
        "user_emote",
        {"guild_id": guild_id, "user_id": uid, "balloon_id": balloon_id, "map_id": map_id},
        room=guild_id,
    )


@sio.on("season_greet")
async def on_season_greet(sid, data=None):
    """拜年：user_id 是對象，要在同一個房間、同一張地圖、站在旁邊。只有活動有寫 greet 時才有。"""
    sess = _get_socket_session(sid)
    if not sess:
        return
    room = _socket_room(sess)
    season = current_season()
    if not room or not season or not season.get("greet"):
        return
    target = str((data or {}).get("user_id") or "")
    uid = str(sess["user_id"])
    if not target.isdigit() or target == uid:
        return
    now = time.time()
    with _xp_lock:
        per_user = _xp_cooldowns.setdefault(uid, {})
        if now - per_user.get("greet_rate", 0.0) < SEASON_GREET_RATE_SECONDS:
            return
        per_user["greet_rate"] = now
        too_soon = now - per_user.get(f"greet:{target}", 0.0) < SEASON_GREET_PAIR_SECONDS
    with _presence_lock:
        players = space_players.get(room) or {}
        me, other = players.get(uid), players.get(target)
        if not me or not other or me.get("map_id") != other.get("map_id"):
            return
        try:
            distance = abs(int(me["x"]) - int(other["x"])) + abs(int(me["y"]) - int(other["y"]))
        except (KeyError, TypeError, ValueError):
            return
        map_id, my_name, other_name = me.get("map_id"), me.get("name"), other.get("name")
    if distance > SEASON_GREET_REACH:
        await sio.emit("season_greet_error", {"code": "far", "user_id": target, "name": other_name}, to=sid)
        return
    if too_soon:
        await sio.emit("season_greet_error", {"code": "too_soon", "user_id": target, "name": other_name}, to=sid)
        return
    with _xp_lock:
        _xp_cooldowns.setdefault(uid, {})[f"greet:{target}"] = now
    try:
        is_new, counts = await asyncio.to_thread(record_season_greeting, season["id"], uid, target, now)
    except Exception as exc:
        log(f"Explore greeting failed: {exc}", level=logging.WARNING, module_name="Explore")
        return
    _mark_space_active(room, uid, now)
    explore_metrics.record_season_greet(_metrics, season["id"], is_new)
    await sio.emit(
        "season_greet",
        {"guild_id": room, "map_id": map_id, "from": uid, "to": target, "phrase": random.randrange(SEASON_GREET_PHRASES)},
        room=room,
    )
    need = int(season["greet"])
    for user_id, count in counts.items():
        # 只告訴這兩個人：誰向誰拜年、自己和幾個人拜過年
        progress = {
            "season_id": season["id"], "from": uid, "to": target, "from_name": my_name, "to_name": other_name,
            "count": count, "need": need, "new": is_new,
        }
        for user_sid in _user_sids(user_id):
            await sio.emit("season_greeted", progress, to=user_sid)
        if season.get("souvenir") and count >= need:
            await _award_souvenir(user_id, season["souvenir"])


# --- 狀態文字：頭上的一行小字（例如「📚 專心中」），不用開口也能讓別人知道自己在做什麼 ---
# 只放在記憶體（space_players[...]["status"]），不寫資料庫、不給 XP。重新進房間時會清掉，
# 遊戲收到 joined 後會把自己目前的狀態再送一次。名稱由遊戲依玩家語言顯示，這裡只存項目 id。
STATUS_PRESETS = ("focus", "work", "music", "game", "eat", "chat", "away")
STATUS_PRESET_EMOJI = {
    "focus": "📚", "work": "💻", "music": "🎧", "game": "🎮", "eat": "🍜", "chat": "💬", "away": "💤",
}
STATUS_CUSTOM_EMOJI = "💭"  # 只有自訂文字、沒選項目時
STATUS_TEXT_MAX = 24
STATUS_RATE_SECONDS = 1.0


def normalize_player_status(payload, guild_id: str = "world") -> dict | None:
    """
    玩家送來的狀態：項目只能是 STATUS_PRESETS 裡的；自訂文字合併空白、最多 24 字，並用聊天的禁字過濾。
    兩個都沒有代表清掉狀態，回傳 None。
    """
    if not isinstance(payload, dict):
        return None
    preset = payload.get("preset")
    if not isinstance(preset, str) or preset not in STATUS_PRESETS:
        preset = None
    raw_text = payload.get("text")
    text = " ".join(raw_text.split())[:STATUS_TEXT_MAX] if isinstance(raw_text, str) else ""
    if text:
        text, _was_filtered = filter_chat_text(text, guild_id)
    if not preset and not text:
        return None
    return {"preset": preset, "text": text or None}


@sio.on("status_set")
async def on_status_set(sid, data=None):
    """設定或清掉自己的狀態文字，廣播給同一個房間（也送給自己，遊戲顯示的是過濾後的文字）。"""
    sess = _get_socket_session(sid)
    if not sess:
        return
    guild_id = _socket_room(sess)
    if not guild_id:
        return
    if isinstance(data, dict) and str(data.get("guild_id", guild_id)) != guild_id:
        return
    request_fields = _request_fields(data)
    uid = str(sess["user_id"])
    now = time.time()
    with _xp_lock:
        per_user = _xp_cooldowns.setdefault(uid, {})
        remaining = STATUS_RATE_SECONDS - (now - per_user.get("status_rate", 0.0))
        if remaining <= 0:
            per_user["status_rate"] = now
    if remaining > 0:
        if request_fields:
            await sio.emit("status_retry", {
                "guild_id": guild_id, **request_fields, "retry_ms": math.ceil(remaining * 1000),
            }, to=sid)
        return

    status = normalize_player_status(data, guild_id)
    with _presence_lock:
        me = (space_players.get(guild_id) or {}).get(uid)
        if me is None:
            return
        me["status"] = status
    _mark_space_active(guild_id, uid, now)
    await sio.emit("user_status", {
        "guild_id": guild_id, "user_id": uid, "status": status, **request_fields,
    }, room=guild_id)


@sio.on("mascot_pet")
@_ordered_room_event("mascot")
async def on_mascot_pet(sid, data=None):
    """摸吉祥物。房間裡的人都看得到愛心；訪客也可以摸，只是不留名字。"""
    ctx = await _decor_context(sid)
    if not ctx:
        return
    sess, guild_id, _server = ctx
    if is_home_room(guild_id):
        return  # 個人房間沒有吉祥物（也不能拿來湊「摸過 3 個空間」的紀念品）
    uid = str(sess["user_id"])
    now = time.time()
    with _xp_lock:
        per_user = _xp_cooldowns.setdefault(uid, {})
        if now - per_user.get("mascot_rate", 0.0) < MASCOT_PET_RATE_SECONDS:
            return
        per_user["mascot_rate"] = now
    with _presence_lock:
        me = (space_players.get(guild_id) or {}).get(uid)
        if me is None:
            return
        name, is_member = me.get("name"), bool(me.get("member"))
    try:
        result = await asyncio.to_thread(pet_space_mascot, guild_id, uid, name, is_member, now)
    except SpaceObjectError as exc:
        await sio.emit("mascot_error", {"guild_id": guild_id, "code": exc.code}, to=sid)
        return
    _mark_space_active(guild_id, uid, now)
    mascot = await asyncio.to_thread(get_space_mascot, guild_id, now)
    await sio.emit(
        "mascot_petted",
        {"guild_id": guild_id, "user_id": uid, "counted": result["counted"], "mascot": mascot},
        room=guild_id,
    )
    # 兩週內摸過 3 個不同空間的吉祥物：連帽熊玩偶
    if await asyncio.to_thread(count_petted_spaces, uid, now) >= SOUVENIR_MASCOT_SPACES:
        await _award_souvenir(uid, SOUVENIR_MASCOT_FRIEND)


@sio.on("mascot_settings")
@_ordered_room_event("mascot")
async def on_mascot_settings(sid, data=None):
    """管理員改名字、換動物、藏起來。只改有送來的欄位；name 是空字串時改回預設名字。"""
    ctx = await _decor_context(sid)
    if not ctx:
        return
    sess, guild_id, _server = ctx
    request_fields = _request_fields(data)
    if not _is_explore_guild_admin(guild_id, sess["user_id"]):
        await sio.emit("mascot_error", {"guild_id": guild_id, "code": "forbidden", **request_fields}, to=sid)
        return
    payload = data if isinstance(data, dict) else {}
    changes = {}
    if "species" in payload:
        changes["species"] = str(payload.get("species") or "")
    if "name" in payload:
        changes["name"] = normalize_mascot_name(payload.get("name"), guild_id)
    if "hidden" in payload:
        changes["hidden"] = bool(payload.get("hidden"))
    if not changes:
        return
    try:
        await asyncio.to_thread(update_space_mascot, guild_id, **changes)
    except SpaceObjectError as exc:
        await sio.emit("mascot_error", {"guild_id": guild_id, "code": exc.code, **request_fields}, to=sid)
        return
    mascot = await asyncio.to_thread(get_space_mascot, guild_id)
    await sio.emit("mascot_state", {"guild_id": guild_id, "mascot": mascot}, room=guild_id)
    if request_fields:
        await sio.emit("mascot_saved", {"guild_id": guild_id, "mascot": mascot, **request_fields}, to=sid)


@sio.on("chat_send")
async def on_chat_send(sid, data=None):
    """伺服內聊天:過濾禁字後廣播,並橋接到 Discord 頻道。"""
    sess = _get_socket_session(sid)
    if not sess:
        await sio.emit("error", {"message": "Unauthorized"}, to=sid)
        return

    payload = data or {}
    # Always the room this socket joined: a client-supplied guild_id would let anyone inject
    # messages into any guild's chat and its bridged Discord channel.
    guild_id = _socket_room(sess)
    if not guild_id:
        return
    text = str(payload.get("text") or "").strip()
    if not text:
        return
    if len(text) > CHAT_MAX_LENGTH:
        text = text[:CHAT_MAX_LENGTH]

    uid = str(sess["user_id"])
    username = sess.get("username", "Unknown")

    # Rate limit。_chat_lock 是同步鎖：鎖裡只能讀寫限流狀態，絕對不能 await。
    # 持有鎖時讓出 event loop，同一個 loop 上的下一個聊天事件會卡在這把鎖，整個 bot 跟著停住。
    now = time.time()
    with _chat_lock:
        limited = now - _chat_last_sent.get(uid, 0.0) < CHAT_RATE_LIMIT_SECONDS
        if not limited:
            _chat_last_sent[uid] = now
    if limited:
        with i18n.use_locale(i18n.resolve_locale(user_id=int(uid))):
            message = t("explore.err.chat_rate_limited")
        await sio.emit("chat_error", {"message": message}, to=sid)
        return

    _mark_space_active(guild_id, uid, now)
    filtered_text, was_filtered = filter_chat_text(text, guild_id)

    _xp, level, leveled_up = await asyncio.to_thread(
        add_user_xp, int(uid), CHAT_XP_AMOUNT, source="chat", cooldown=CHAT_XP_COOLDOWN_SECONDS,
    )

    message = _make_chat_message(guild_id, uid, username, filtered_text, source="game", level=level)
    message["filtered"] = was_filtered
    _append_chat_history(guild_id, message)

    await sio.emit("chat_message", message, room=guild_id)
    if leveled_up:
        await _broadcast_level_up(guild_id, uid, level)

    await _forward_chat_to_discord(guild_id, username, filtered_text, uid)


@sio.on("telemetry_boot")
async def on_telemetry_boot(sid, data=None):
    """
    Boot timing reported once per connection: cumulative milliseconds from page start to each
    boot phase. Only the bucketed distribution per platform is kept (no user or guild id).
    """
    with _session_lock:
        sess = socket_sessions.get(sid)
        if not sess or sess.get("boot_reported"):
            return
        sess["boot_reported"] = True
        platform = sess.get("platform")
    try:
        explore_metrics.record_boot(_metrics, platform, (data or {}).get("phases") if isinstance(data, dict) else None)
    except Exception as exc:
        log(f"Explore metrics boot report failed: {exc}", level=logging.DEBUG, module_name="Explore")


@sio.on("telemetry_login")
async def on_telemetry_login(sid, data=None):
    """
    Login step timing reported once per connection, as soon as the socket connects (so it also
    covers players who leave before the wait room ends). Same privacy rules as telemetry_boot.
    """
    with _session_lock:
        sess = socket_sessions.get(sid)
        if not sess or sess.get("login_reported"):
            return
        sess["login_reported"] = True
        platform = sess.get("platform")
    try:
        explore_metrics.record_login(_metrics, platform, (data or {}).get("marks") if isinstance(data, dict) else None)
    except Exception as exc:
        log(f"Explore metrics login report failed: {exc}", level=logging.DEBUG, module_name="Explore")


# --- Music Socket.IO Events ---

@sio.on("music_get")
async def on_music_get(sid, data=None):
    """
    Request current music state. The guild is auto-detected from the caller's voice channel.
    Responds with music_update only to the requesting sid.
    """
    sess = _get_socket_session(sid)
    if not sess:
        await sio.emit("error", {"message": "Unauthorized"}, to=sid)
        return

    if not _music_available:
        await _set_socket_music_room(sid, None)
        await sio.emit("music_update", {"playing": False, "available": False}, to=sid)
        return

    try:
        user_id = int(sess["user_id"])
    except (ValueError, TypeError):
        await _set_socket_music_room(sid, None)
        await sio.emit("music_update", {"playing": False, "available": False}, to=sid)
        return

    guild, guild_id = _find_user_music_guild(user_id)
    if not guild:
        await _set_socket_music_room(sid, None)
        await sio.emit("music_update", {"playing": False, "available": False}, to=sid)
        return

    await _set_socket_music_room(sid, guild_id)

    gid = str(guild_id)
    state = _get_music_state(guild_id)
    if state:
        await sio.emit("music_update", {"guild_id": gid, "playing": True, "available": True, **state}, to=sid)
    else:
        await sio.emit("music_update", {"guild_id": gid, "playing": False, "available": True}, to=sid)


@sio.on("music_action")
async def on_music_action(sid, data=None):
    """
    Control music via Socket.IO. Guild is auto-detected from the caller's voice channel;
    the caller must be co-located with the bot. Broadcasts music_update to the guild room.
    Payload: {action: "next|pause|play|seek|recommend", data: <optional>}
    """
    sess = _get_socket_session(sid)
    if not sess:
        await sio.emit("error", {"message": "Unauthorized"}, to=sid)
        return

    if not _music_available:
        await sio.emit("music_error", {"message": "Music module not available"}, to=sid)
        return

    payload = data or {}
    action = str(payload.get("action") or "").lower().strip()
    action_data = payload.get("data")

    VALID_ACTIONS = {'next', 'pause', 'play', 'seek', 'recommend'}
    if action not in VALID_ACTIONS:
        await sio.emit("music_error", {"message": f"Invalid action. Valid: {', '.join(sorted(VALID_ACTIONS))}"}, to=sid)
        return

    try:
        user_id = int(sess["user_id"])
    except (ValueError, TypeError):
        await sio.emit("music_error", {"message": "Invalid session"}, to=sid)
        return

    guild, guild_id = _find_user_music_guild(user_id)
    if not guild:
        await _set_socket_music_room(sid, None)
        await sio.emit("music_error", {"message": "You are not in any voice channel with the bot"}, to=sid)
        return

    await _set_socket_music_room(sid, guild_id)

    if not guild.voice_client:
        await sio.emit("music_error", {"message": "No active player"}, to=sid)
        return

    # 與 Discord 端相同的擁有者／投票規則，由 Music cog 判斷
    try:
        reply = await _music_api_call(guild, user_id, action, action_data)
    except Exception as e:
        log(f"Socket music_action '{action}' failed: {e}", level=logging.WARNING, module_name="Explore")
        await sio.emit("music_error", {"message": str(e)}, to=sid)
        return
    if reply is None:
        await sio.emit("music_error", {"message": "Music module not available"}, to=sid)
        return
    if not reply.ok:
        await sio.emit("music_error", {"message": reply.content, "code": reply.code}, to=sid)
        return
    if reply.code == "vote":
        await sio.emit("music_notice", {"message": reply.content, **(reply.data or {})}, to=sid)

    await _emit_music_update(guild.id)


# --- 狀態訊息：bot 在管理員指定的頻道維護一則訊息，不開 Activity 的人也看得到空間裡現在的樣子 ---
# 內容：誰在裡面（坐著或走動、狀態文字）、自動風琴在播什麼、共同成長、最近 7 天來過幾位、吉祥物，加一個進入按鈕。
# 隱私和門牌卡片一樣：只列伺服器成員的名字；其他伺服器的訪客、選擇不被列出的人只算人數。
# 曲名只在 bot 所在的語音頻道 @everyone 看得到時才顯示（頻道裡的人不一定看得到那個語音頻道）。
# 每 20 秒檢查一次，內容變了才編輯；摘要存在設定裡，bot 重啟後不會把每則訊息都重新編輯一次。
# 有人刪掉那則訊息（或整個頻道）就當作關掉，不會再貼一則新的。

STATUS_MESSAGE_CONFIG_KEY = "explore_status_message"  # {"channel_id", "message_id", "digest"}；關掉時是 None
STATUS_MESSAGE_TICK_SECONDS = 20
STATUS_MESSAGE_LIST_LIMIT = 15
STATUS_MESSAGE_COLOR = 0x5CA9FF
_status_message_targets: dict[str, dict] | None = None  # guild_id -> 設定；None 代表還沒從資料庫讀
_status_message_load_lock = threading.Lock()
_announcement_locks = WeakValueDictionary()


def _announcement_lock(guild_id, key: str) -> asyncio.Lock:
    return _announcement_locks.setdefault((str(guild_id), key), asyncio.Lock())


async def _save_announcement_config(guild_id, key, entry) -> bool:
    try:
        if await asyncio.to_thread(set_server_config, int(guild_id), key, entry):
            return True
    except Exception as error:
        log(f"Explore {key} write failed: {type(error).__name__}", level=logging.WARNING, module_name="Explore")
        return False
    log(f"Explore {key} write failed", level=logging.WARNING, module_name="Explore")
    return False


def _load_status_message_targets() -> dict[str, dict]:
    """所有開了狀態訊息的伺服器（只在第一次用到時讀資料庫，之後由指令維護）。"""
    global _status_message_targets
    with _status_message_load_lock:
        if _status_message_targets is None:
            targets = {}
            for guild_id, entry in (get_all_server_config_key(STATUS_MESSAGE_CONFIG_KEY) or {}).items():
                if isinstance(entry, dict) and str(entry.get("channel_id") or "").isdigit() \
                        and str(entry.get("message_id") or "").isdigit():
                    targets[str(guild_id)] = dict(entry)
            _status_message_targets = targets
        return _status_message_targets


def count_recent_space_visitors(guild_id, now: float | None = None) -> int:
    """最近 7 天來過這個空間的人數（成員和其他伺服器的訪客都算；選擇不被列出的人本來就沒有紀錄）。"""
    now = time.time() if now is None else float(now)
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM explore_space_visits WHERE space_key = ? AND last_visit >= ?",
            (_space_key(guild_id), now - VISIT_KEEP_SECONDS),
        ).fetchone()
    return int(row[0]) if row else 0


def _status_message_stored(guild_id, user_ids, preferred_locale=None) -> dict:
    """狀態訊息要從資料庫讀的部分（在工作執行緒跑）。"""
    gid = str(guild_id)
    return {
        "locale": _status_message_locale(gid, preferred_locale),
        "enabled": bool(get_explore_server(int(gid)).get("enabled")),
        "minutes": get_space_growth_minutes(gid),
        "recent": count_recent_space_visitors(gid),
        "hidden": {str(uid) for uid in user_ids if is_visits_hidden(uid)},
        "mascot": get_space_mascot(gid),
    }


def _status_message_locale(guild_id, preferred_locale=None) -> str:
    """伺服器的語言：/language 的伺服器設定，沒有就用伺服器在 Discord 的偏好語言。"""
    try:
        return i18n.resolve_locale(guild_id=int(guild_id), discord_locale=preferred_locale)
    except Exception:
        return i18n.DEFAULT_LOCALE


def _status_message_music(guild) -> dict | None:
    """正在播放的歌；bot 所在的語音頻道不是 @everyone 都看得到時不顯示。"""
    channel = getattr(getattr(guild, "voice_client", None), "channel", None)
    default_role = getattr(guild, "default_role", None)
    if channel is None or default_role is None:
        return None
    try:
        if not channel.permissions_for(default_role).view_channel:
            return None
        state = _get_music_state(int(guild.id))
    except Exception:
        return None
    if not state or state.get("is_paused") or not state.get("title"):
        return None
    return {"title": str(state.get("title"))[:200], "author": str(state.get("author") or "")[:100]}


def _status_message_snapshot(guild, players: list[dict], stored: dict) -> dict:
    """
    狀態訊息顯示的內容（純資料，用來比較有沒有變）。players 是 space_players 的複本。
    成長用整數小時，才不會每分鐘都要編輯一次。
    """
    listed = []
    unnamed = 0
    # 坐著的人排前面，再依名字排，順序穩定才不會白白編輯
    for player in sorted(players, key=lambda p: (not p.get("seat"), str(p.get("name") or "").lower(), str(p.get("user_id")))):
        uid = str(player.get("user_id"))
        if not player.get("member") or uid in stored["hidden"] or len(listed) >= STATUS_MESSAGE_LIST_LIMIT:
            unnamed += 1
            continue
        member = guild.get_member(int(uid)) if uid.isdigit() else None
        name = getattr(member, "display_name", None) or player.get("name") or "?"
        listed.append({
            "name": str(name)[:VISIT_NAME_MAX],
            "seated": bool(player.get("seat")),
            "status": player.get("status") or None,
        })
    minutes = int(stored["minutes"])
    thresholds = sorted(
        int(item["unlock"]) * 60 for item in _get_furniture_catalog().values() if item.get("unlock")
    )
    next_unlock = next((value for value in thresholds if value > minutes), None)
    mascot = stored.get("mascot")
    return {
        "locale": stored["locale"],
        "name": str(getattr(guild, "name", "") or ""),
        "enabled": bool(stored["enabled"]),
        "players": listed,
        "unnamed": unnamed,
        "hours": minutes // 60,
        "next_unlock_hours": None if next_unlock is None else -(-(next_unlock - minutes) // 60),
        "recent": int(stored["recent"]),
        "music": _status_message_music(guild),
        # 藏起來的吉祥物不出現；被摸的總次數不放，不然每摸一下就要編輯一次
        "mascot": None if not mascot or mascot.get("hidden") else {
            key: mascot.get(key) for key in ("species", "name", "level", "mood", "today")
        },
    }


def _status_message_digest(snapshot: dict) -> str:
    raw = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _status_label(status) -> str:
    """狀態文字在 Discord 裡的樣子；呼叫端要先設定語言。"""
    if not isinstance(status, dict):
        return ""
    preset = status.get("preset") if status.get("preset") in STATUS_PRESETS else None
    text = status.get("text")
    emoji = STATUS_PRESET_EMOJI[preset] if preset else STATUS_CUSTOM_EMOJI
    if text:
        return f"{emoji} {discord.utils.escape_markdown(str(text))}"
    if preset:
        return f"{emoji} {t(f'explore.status.preset.{preset}')}"
    return ""


def _status_message_embed(snapshot: dict) -> discord.Embed:
    """依快照畫出嵌入訊息；呼叫端要先切到 snapshot["locale"]。"""
    embed = discord.Embed(title=t("explore.status.title", name=snapshot["name"]), color=STATUS_MESSAGE_COLOR)
    lines = []
    players = snapshot["players"]
    total = len(players) + snapshot["unnamed"]
    if not snapshot["enabled"]:
        lines.append(t("explore.status.disabled"))
    elif total:
        lines.append(t("explore.status.here", count=total))
        for player in players:
            line = f"{'🪑' if player['seated'] else '🚶'} **{discord.utils.escape_markdown(player['name'])}**"
            label = _status_label(player.get("status"))
            if label:
                line += f" · {label}"
            lines.append(line)
        if snapshot["unnamed"]:
            lines.append(t("explore.status.others", count=snapshot["unnamed"]))
    else:
        lines.append(t("explore.status.empty"))
    embed.description = "\n".join(lines)
    music = snapshot.get("music")
    if snapshot["enabled"] and music:
        title = discord.utils.escape_markdown(music["title"])
        author = discord.utils.escape_markdown(music["author"]) if music.get("author") else ""
        embed.add_field(name=t("explore.status.music"), value=f"{title} — {author}" if author else title, inline=False)
    growth = t("explore.status.growth_value", count=snapshot["hours"])
    if snapshot["next_unlock_hours"] is None:
        growth += "\n" + t("explore.status.all_unlocked")
    else:
        growth += "\n" + t("explore.status.next_unlock", count=snapshot["next_unlock_hours"])
    embed.add_field(name=t("explore.status.growth"), value=growth, inline=True)
    embed.add_field(name=t("explore.status.recent"), value=t("explore.status.recent_value", count=snapshot["recent"]), inline=True)
    mascot = snapshot.get("mascot")
    if snapshot["enabled"] and mascot:
        species = mascot["species"] if mascot.get("species") in MASCOT_SPECIES else MASCOT_DEFAULT_SPECIES
        name = discord.utils.escape_markdown(mascot.get("name") or t(f"explore.status.mascot_name.{species}"))
        value = f"{MASCOT_EMOJI[species]} **{name}** · Lv.{int(mascot.get('level') or 1)}"
        value += "\n" + t(f"explore.status.mascot_mood.{mascot.get('mood') or 'new'}")
        if mascot.get("today"):
            value += "\n" + t("explore.status.mascot_today", count=int(mascot["today"]))
        embed.add_field(name=t("explore.status.mascot"), value=value, inline=True)
    embed.set_footer(text=t("explore.status.footer"))
    embed.timestamp = discord.utils.utcnow()
    return embed


class StatusMessageView(i18n.I18nView):
    """狀態訊息下面的進入按鈕（常駐，bot 重啟後舊訊息的按鈕也能用）。"""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label=i18n.K("explore.status.enter"), style=discord.ButtonStyle.primary, emoji="🏠", custom_id="explore_status_enter")
    async def enter_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.launch_activity()


async def _status_message_render(guild) -> tuple[dict, discord.Embed, StatusMessageView]:
    """讀目前的狀態，回傳 (快照, 嵌入訊息, 按鈕)。文字用伺服器的語言。"""
    gid = str(guild.id)
    with _presence_lock:
        players = [dict(p) for p in (space_players.get(gid) or {}).values()]
    stored = await asyncio.to_thread(
        _status_message_stored, gid, [p.get("user_id") for p in players], getattr(guild, "preferred_locale", None)
    )
    snapshot = _status_message_snapshot(guild, players, stored)
    with i18n.use_locale(snapshot["locale"]):
        return snapshot, _status_message_embed(snapshot), StatusMessageView()


async def _save_status_message_target(guild_id, entry: dict | None) -> bool:
    gid = str(guild_id)
    targets = await asyncio.to_thread(_load_status_message_targets)
    if not await _save_announcement_config(gid, STATUS_MESSAGE_CONFIG_KEY, entry):
        return False
    if entry is None:
        targets.pop(gid, None)
    else:
        targets[gid] = dict(entry)
    return True


async def _remove_status_post(gid, entry, channel=None) -> None:
    if channel is None:
        channel = bot.get_channel(int(entry["channel_id"]))
    if channel is None:
        return
    try:
        await channel.get_partial_message(int(entry["message_id"])).delete()
    except discord.NotFound:
        pass
    except (discord.HTTPException, OSError) as e:
        log(f"Explore status delete failed for guild {gid}: {type(e).__name__}", level=logging.WARNING, module_name="Explore")


async def _delete_status_message(guild_id) -> bool:
    """Only retire the old post after its removal from storage has committed."""
    gid = str(guild_id)
    async with _announcement_lock(gid, STATUS_MESSAGE_CONFIG_KEY):
        targets = await asyncio.to_thread(_load_status_message_targets)
        entry = targets.get(gid)
        if entry is None:
            return True
        if not await _save_status_message_target(gid, None):
            return False
        await _remove_status_post(gid, entry)
        return True


async def post_status_message(guild, channel) -> bool:
    """Keep the previous destination until the new post is durably tracked."""
    async with _announcement_lock(guild.id, STATUS_MESSAGE_CONFIG_KEY):
        return await _post_status_message_locked(guild, channel)


async def _post_status_message_locked(guild, channel) -> bool:
    targets = await asyncio.to_thread(_load_status_message_targets)
    previous = targets.get(str(guild.id))
    snapshot, embed, view = await _status_message_render(guild)
    try:
        message = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.HTTPException) as e:
        log(f"Explore status message send failed for guild {guild.id}: {e}", level=logging.WARNING, module_name="Explore")
        return False
    entry = {
        "channel_id": str(channel.id),
        "message_id": str(message.id),
        "digest": _status_message_digest(snapshot),
    }
    if not await _save_status_message_target(guild.id, entry):
        await _remove_status_post(guild.id, entry, channel)
        return False
    if previous:
        await _remove_status_post(guild.id, previous)
    return True


async def refresh_status_message(guild_id, force: bool = False) -> None:
    """內容變了就編輯那則狀態訊息。訊息或頻道不見了就關掉；沒有權限時等內容再變才重試。"""
    async with _announcement_lock(guild_id, STATUS_MESSAGE_CONFIG_KEY):
        await _refresh_status_message_locked(guild_id, force)


async def _refresh_status_message_locked(guild_id, force: bool) -> None:
    gid = str(guild_id)
    targets = await asyncio.to_thread(_load_status_message_targets)
    entry = targets.get(gid)
    if entry is None:
        return
    guild = bot.get_guild(int(gid))
    if guild is None:
        return  # bot 不在這個伺服器（或還沒載入）：設定先留著
    snapshot, embed, view = await _status_message_render(guild)
    digest = _status_message_digest(snapshot)
    if digest == entry.get("digest") and not force:
        return
    channel = guild.get_channel(int(entry["channel_id"]))
    try:
        if channel is None:
            gone = True  # 頻道被刪掉了（bot 準備好之後，頻道都在快取裡）
        else:
            await channel.get_partial_message(int(entry["message_id"])).edit(embed=embed, view=view)
            gone = False
    except discord.NotFound:
        gone = True
    except discord.Forbidden as e:
        gone = False
        log(f"Explore status message edit forbidden for guild {gid}: {e}", level=logging.WARNING, module_name="Explore")
    except discord.HTTPException as e:
        log(f"Explore status message edit failed for guild {gid}: {e}", level=logging.WARNING, module_name="Explore")
        return  # 暫時性錯誤：下一輪再試
    if gone:
        log(f"Explore status message for guild {gid} is gone; turning it off", module_name="Explore")
        if targets.get(gid) is entry:
            await _save_status_message_target(gid, None)
        return
    # 沒有權限時也記下摘要：不要每 20 秒重試一次，等內容再變才試
    if targets.get(gid) is entry:
        await _save_status_message_target(gid, {**entry, "digest": digest})


async def _status_message_loop() -> None:
    """bot 準備好之後一直跑：每 20 秒檢查每則狀態訊息。"""
    while True:
        try:
            targets = await asyncio.to_thread(_load_status_message_targets)
            for gid in list(targets):
                try:
                    await refresh_status_message(gid)
                except Exception as exc:
                    log(f"Explore status message refresh failed for guild {gid}: {exc}", level=logging.WARNING, module_name="Explore")
        except Exception as exc:
            log(f"Explore status message loop failed: {exc}", level=logging.WARNING, module_name="Explore")
        await asyncio.sleep(STATUS_MESSAGE_TICK_SECONDS)


# --- 每週回顧：管理員開了之後，每週日晚上 8 點（UTC+8）在指定頻道貼一則這一週的回顧 ---
# 內容：7 天內來過的成員（名單規則和門牌卡片一樣）與其他伺服器訪客的人數、這週大家一起待了多久與解鎖幾件家具、
# 吉祥物長大沒、被摸了幾次（每人 20 小時算一次的那個數字）、新留言與新擺的東西。
# 共同成長和被摸的次數只存總數，所以設定裡記下上一次的總數，相減就是這一週的量（不另外記誰做了什麼）。
# 沒人來、沒長大、沒留言的那週不貼。bot 在那個時間沒開，開機後 24 小時內補貼，再晚就跳過那一週。
# 頻道被刪掉就關掉；沒有權限時留著設定，下週再試。預設關閉。

WEEKLY_RECAP_CONFIG_KEY = "explore_weekly_recap"  # {"channel_id", "since", "minutes", "pets", "level"}；關掉時是 None
WEEKLY_RECAP_WEEKDAY = 6  # 星期日（Python 的 weekday()）
WEEKLY_RECAP_HOUR = 20
WEEKLY_RECAP_LATE_SECONDS = 24 * 3600
WEEKLY_RECAP_TICK_SECONDS = 300
WEEKLY_RECAP_PERIOD_SECONDS = 7 * 24 * 3600
WEEKLY_RECAP_COLOR = 0xF2B33D


def weekly_recap_boundary(now: float) -> float:
    """now 之前（含）最近一次的「星期日晚上 8 點」（UTC+8）的時間戳。"""
    tz = explore_metrics._DAY_TZ
    local = datetime.datetime.fromtimestamp(float(now), tz)
    days_back = (local.weekday() - WEEKLY_RECAP_WEEKDAY) % 7
    candidate = (local - datetime.timedelta(days=days_back)).replace(
        hour=WEEKLY_RECAP_HOUR, minute=0, second=0, microsecond=0,
    )
    if candidate.timestamp() > float(now):
        candidate -= datetime.timedelta(days=7)
    return candidate.timestamp()


def _weekly_recap_baseline(guild_id, now: float) -> dict:
    """回顧要相減的總數：現在的共同成長分鐘數、吉祥物被摸的次數與等級。"""
    mascot = get_space_mascot(guild_id, now)
    return {
        "since": float(now),
        "minutes": get_space_growth_minutes(guild_id),
        "pets": int(mascot.get("pets_total") or 0),
        "level": int(mascot.get("level") or 1),
    }


def weekly_recap_due(entry: dict, now: float) -> str | None:
    """
    這一則設定現在要做什麼：None（還沒到）、"send"（該貼了）、"late"（錯過超過 24 小時，跳過這週）。
    上一次（或開啟時）的時間在最近一次的星期日 8 點之前，才算到了。
    """
    boundary = weekly_recap_boundary(now)
    try:
        since = float(entry.get("since") or 0)
    except (TypeError, ValueError):
        since = 0.0
    if since >= boundary:
        return None
    return "late" if now - boundary > WEEKLY_RECAP_LATE_SECONDS else "send"


def _weekly_recap_stored(guild_id, entry: dict, now: float, preferred_locale=None) -> dict:
    """回顧要從資料庫讀的部分（在工作執行緒跑）。entry 沒有總數時（預覽）只算 7 天內的東西。"""
    gid = str(guild_id)
    key = _space_key(gid)
    week_start = float(now) - WEEKLY_RECAP_PERIOD_SECONDS
    visits = get_space_visits(gid, None, now)
    baseline = _weekly_recap_baseline(gid, now)
    mascot = get_space_mascot(gid, now)
    with db.get_connection() as conn:
        notes = conn.execute(
            "SELECT COUNT(*) FROM explore_space_notes WHERE space_key = ? AND created_at >= ?", (key, week_start)
        ).fetchone()[0]
        objects = conn.execute(
            "SELECT COUNT(*) FROM explore_space_objects WHERE space_key = ? AND created_at >= datetime(?, 'unixepoch')",
            (key, int(week_start)),
        ).fetchone()[0]
    has_totals = all(isinstance(entry.get(name), (int, float)) for name in ("minutes", "pets", "level"))
    before_minutes = int(entry["minutes"]) if has_totals else baseline["minutes"]
    return {
        "locale": _status_message_locale(gid, preferred_locale),
        "enabled": bool(get_explore_server(int(gid)).get("enabled")),
        "members": [member["name"] for member in visits["members"]],
        "more": int(visits["more"]),
        "guests": int(visits["others"]),
        "minutes_total": baseline["minutes"],
        # 總數只會增加；資料被清掉之類的情況就當作這週沒有
        "minutes": max(0, baseline["minutes"] - before_minutes) if has_totals else None,
        "unlocked": len(_growth_unlocks_between(before_minutes, baseline["minutes"])) if has_totals else 0,
        "pets": max(0, baseline["pets"] - int(entry["pets"])) if has_totals else None,
        "grew": has_totals and baseline["level"] > int(entry["level"]),
        "mascot": None if mascot.get("hidden") else {
            key_: mascot.get(key_) for key_ in ("species", "name", "level")
        },
        "notes": int(notes or 0),
        "objects": int(objects or 0),
        "baseline": baseline,
    }


def weekly_recap_is_empty(stored: dict) -> bool:
    """沒人來、沒一起待、沒留言也沒擺東西的一週。"""
    visitors = len(stored["members"]) + stored["more"] + stored["guests"]
    return not (visitors or stored["minutes"] or stored["notes"] or stored["objects"])


def _format_hours(minutes: int) -> str:
    hours = max(0, int(minutes)) / 60
    return f"{hours:.1f}".rstrip("0").rstrip(".") if hours < 10 else str(int(hours))


def _weekly_recap_embed(guild, stored: dict, now: float) -> discord.Embed:
    """依讀到的內容畫出嵌入訊息；呼叫端要先切到 stored["locale"]。"""
    escape = discord.utils.escape_markdown
    embed = discord.Embed(
        title=t("explore.weekly.title", name=str(getattr(guild, "name", "") or "")),
        description=t(
            "explore.weekly.period",
            start=f"<t:{int(now - WEEKLY_RECAP_PERIOD_SECONDS)}:D>", end=f"<t:{int(now)}:D>",
        ),
        color=WEEKLY_RECAP_COLOR,
    )
    visitors = len(stored["members"]) + stored["more"] + stored["guests"]
    lines = [t("explore.weekly.visitors_value", count=visitors) if visitors else t("explore.weekly.visitors_none")]
    if stored["members"]:
        lines.append(" · ".join(escape(str(name)) for name in stored["members"]))
    if stored["more"]:
        lines.append(t("explore.weekly.more_members", count=stored["more"]))
    if stored["guests"]:
        lines.append(t("explore.weekly.guests", count=stored["guests"]))
    embed.add_field(name=t("explore.weekly.visitors"), value="\n".join(lines), inline=False)

    growth = []
    if stored["minutes"] is not None:
        growth.append(t("explore.weekly.growth_week", hours=_format_hours(stored["minutes"])))
    growth.append(t("explore.weekly.growth_total", hours=_format_hours(stored["minutes_total"])))
    if stored["unlocked"]:
        growth.append(t("explore.weekly.unlocked", count=stored["unlocked"]))
    embed.add_field(name=t("explore.weekly.growth"), value="\n".join(growth), inline=True)

    mascot = stored.get("mascot")
    if mascot:
        species = mascot["species"] if mascot.get("species") in MASCOT_SPECIES else MASCOT_DEFAULT_SPECIES
        name = escape(mascot.get("name") or t(f"explore.status.mascot_name.{species}"))
        value = [f"{MASCOT_EMOJI[species]} **{name}** · Lv.{int(mascot.get('level') or 1)}"]
        if stored["grew"]:
            value.append(t("explore.weekly.mascot_grew"))
        if stored["pets"]:
            value.append(t("explore.weekly.mascot_pets", count=stored["pets"]))
        embed.add_field(name=t("explore.status.mascot"), value="\n".join(value), inline=True)

    traces = []
    if stored["notes"]:
        traces.append(t("explore.weekly.notes", count=stored["notes"]))
    if stored["objects"]:
        traces.append(t("explore.weekly.objects", count=stored["objects"]))
    if traces:
        embed.add_field(name=t("explore.weekly.traces"), value="\n".join(traces), inline=False)
    embed.set_footer(text=t("explore.weekly.footer"))
    return embed


async def _weekly_recap_render(guild, entry: dict, now: float) -> tuple[dict, discord.Embed]:
    stored = await asyncio.to_thread(
        _weekly_recap_stored, guild.id, entry, now, getattr(guild, "preferred_locale", None)
    )
    with i18n.use_locale(stored["locale"]):
        return stored, _weekly_recap_embed(guild, stored, now)


def _load_weekly_recap_targets() -> dict[str, dict]:
    targets = {}
    for guild_id, entry in (get_all_server_config_key(WEEKLY_RECAP_CONFIG_KEY) or {}).items():
        if isinstance(entry, dict) and str(entry.get("channel_id") or "").isdigit():
            targets[str(guild_id)] = dict(entry)
    return targets


async def run_weekly_recap(guild_id, entry: dict, now: float | None = None) -> str:
    """
    檢查一個伺服器的每週回顧，回傳做了什麼：
    "wait"、"sent"、"empty"（沒什麼可說，沒貼）、"late"（錯過太久，跳過）、"disabled"（空間關著，沒貼）、
    "gone"（頻道不見了，關掉）、"failed"（沒有權限或 Discord 出錯，設定照樣往下一週）、"missing"（bot 不在那個伺服器）。
    """
    now = time.time() if now is None else float(now)
    gid = str(guild_id)
    due = weekly_recap_due(entry, now)
    if due is None:
        return "wait"
    guild = bot.get_guild(int(gid))
    if guild is None:
        return "missing"  # bot 不在這個伺服器（或還沒載入）：設定先留著
    # Render outside the lock: a slow snapshot must not prevent an admin from
    # disabling the recap or switching its channel before the post goes out.
    if due == "send":
        stored, embed = await _weekly_recap_render(guild, entry, now)
        baseline = stored["baseline"]
    else:
        baseline = await asyncio.to_thread(_weekly_recap_baseline, gid, now)

    async with _announcement_lock(gid, WEEKLY_RECAP_CONFIG_KEY):
        current = await asyncio.to_thread(get_server_config, int(gid), WEEKLY_RECAP_CONFIG_KEY, None)
        if current != entry:
            return "wait"
        result = due
        if due == "send":
            channel = guild.get_channel(int(entry["channel_id"]))
            if channel is None:
                log(f"Explore weekly recap channel for guild {gid} is gone; turning it off", module_name="Explore")
                result = "gone"
            elif not stored["enabled"]:
                result = "disabled"
            elif weekly_recap_is_empty(stored):
                result = "empty"

        # The existing policy is one attempt per week even on delivery failure.
        # Commit its boundary before sending: a failed write can be retried by the
        # next tick, and there's no second write after sending that could replay it.
        next_entry = None if result == "gone" else {"channel_id": str(entry["channel_id"]), **baseline}
        if not await _save_announcement_config(gid, WEEKLY_RECAP_CONFIG_KEY, next_entry):
            return "failed"
        if result == "send":
            try:
                await channel.send(embed=embed, view=StatusMessageView(), allowed_mentions=discord.AllowedMentions.none())
                result = "sent"
            except (discord.HTTPException, OSError) as e:
                log(f"Explore weekly recap send failed for guild {gid}: {type(e).__name__}", level=logging.WARNING, module_name="Explore")
                result = "failed"
    explore_metrics.record_weekly_recap(_metrics, result)
    return result


async def _weekly_recap_loop() -> None:
    """bot 準備好之後一直跑：每 5 分鐘看一次有沒有該貼的回顧。"""
    while True:
        try:
            targets = await asyncio.to_thread(_load_weekly_recap_targets)
            for gid, entry in targets.items():
                try:
                    await run_weekly_recap(gid, entry)
                except Exception as exc:
                    log(f"Explore weekly recap failed for guild {gid}: {exc}", level=logging.WARNING, module_name="Explore")
        except Exception as exc:
            log(f"Explore weekly recap loop failed: {exc}", level=logging.WARNING, module_name="Explore")
        await asyncio.sleep(WEEKLY_RECAP_TICK_SECONDS)


# --- Discord Commands ---

class PlayView(i18n.I18nView):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label=i18n.K("explore.btn.play"), style=discord.ButtonStyle.primary, custom_id="explore_play_button")
    async def play_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.launch_activity()

bot.add_view(PlayView())
bot.add_view(StatusMessageView())
on_ready_tasks.append(_status_message_loop)
on_ready_tasks.append(_visitor_snapshot_loop)
on_ready_tasks.append(_weekly_recap_loop)

@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@bot.tree.command(name=app_commands.locale_str("explore", i18n_key="cmd.explore.explore.name"), description=app_commands.locale_str("Launch the Explore space", i18n_key="cmd.explore.explore.desc"))
async def explore_command(interaction: discord.Interaction):
    await interaction.response.launch_activity()
    embed = discord.Embed(
        title=t("explore.embed.title"),
        description=t("explore.embed.playing_desc", user=interaction.user.display_name),
        color=discord.Color.blue()
    )
    embed.set_thumbnail(url=interaction.user.display_avatar.url)
    await interaction.followup.send(embed=embed, view=PlayView())

@app_commands.allowed_installs(guilds=True, users=False)
@app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
@app_commands.default_permissions(manage_guild=True)
class ExplorerCommands(commands.GroupCog, name=app_commands.locale_str("explore-settings", i18n_key="cmd.explore.explore_settings.root.name")):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        """語音看板：有人進出語音頻道、靜音時，空間裡的看板馬上跟著變（沒有人在那個空間就什麼都不做）。"""
        guild = getattr(member, "guild", None)
        if guild is not None:
            await _sync_space_voice_safely(str(guild.id))

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent):
        """離開或被踢出伺服器：立刻收回這個伺服器空間的存取（raw 事件不管成員在不在快取都會觸發）。"""
        await _on_member_left(payload.guild_id, payload.user.id)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """Discord 頻道 → 遊戲內聊天橋接。"""
        if message.author.bot or not message.guild:
            return
        gid = str(message.guild.id)
        channel_id = _get_chat_bridge_channel_id(gid)
        if not channel_id or message.channel.id != channel_id:
            return
        text = str(message.content or "").strip()
        if not text:
            return
        if len(text) > CHAT_MAX_LENGTH:
            text = text[:CHAT_MAX_LENGTH]

        filtered_text, _was_filtered = filter_chat_text(text, gid)
        display_name = message.author.display_name or message.author.name
        chat_message = _make_chat_message(gid, message.author.id, display_name, filtered_text, source="discord")
        _append_chat_history(gid, chat_message)
        # 不是整個房間：只送給在 Discord 上也看得到這個頻道的玩家
        channel = _get_chat_bridge_channel(gid)
        if channel is None:
            return
        for sid in _bridge_reader_sids(gid, channel):
            await sio.emit("chat_message", chat_message, to=sid)

    @app_commands.command(name=app_commands.locale_str("setup", i18n_key="cmd.explore.explore_settings.setup.name"), description=app_commands.locale_str("Enable or configure the Explore space", i18n_key="cmd.explore.explore_settings.setup.desc"))
    @app_commands.choices(enabled=[
        app_commands.Choice(name=app_commands.locale_str("Enable", i18n_key="cmd.explore.explore_settings.setup.choice.1"), value=1),
        app_commands.Choice(name=app_commands.locale_str("Disable", i18n_key="cmd.explore.explore_settings.setup.choice.0"), value=0),
    ])
    async def setup(self, interaction: discord.Interaction, enabled: int):
        toggle_explore_server(interaction.guild.id, bool(enabled))
        status = t("common.state.enabled") if enabled else t("common.state.disabled")
        await interaction.response.send_message(t("explore.msg.setup_toggled", status=status))

    @app_commands.command(name=app_commands.locale_str("privacy", i18n_key="cmd.explore.explore_settings.privacy.name"), description=app_commands.locale_str("Set whether this server is listed in the Explore lobby", i18n_key="cmd.explore.explore_settings.privacy.desc"))
    @app_commands.choices(public=[
        app_commands.Choice(name=app_commands.locale_str("Public", i18n_key="cmd.explore.explore_settings.privacy.choice.1"), value=1),
        app_commands.Choice(name=app_commands.locale_str("Private", i18n_key="cmd.explore.explore_settings.privacy.choice.0"), value=0),
    ])
    async def privacy(self, interaction: discord.Interaction, public: int):
        set_explore_privacy(interaction.guild.id, bool(public))
        status = t("explore.value.public") if public else t("explore.value.private")
        visibility = t("explore.value.visible") if public else t("explore.value.not_visible")
        await interaction.response.send_message(t("explore.msg.privacy_set", status=status, visibility=visibility))

    @app_commands.command(name=app_commands.locale_str("require-join", i18n_key="cmd.explore.explore_settings.require_join.name"), description=app_commands.locale_str("Require joining the server before entering Explore", i18n_key="cmd.explore.explore_settings.require_join.desc"))
    async def require_join(
        self,
        interaction: discord.Interaction,
        enabled: bool,
        invite_link: str | None = None,
    ):
        if interaction.guild is None:
            await interaction.response.send_message(t("explore.err.guild_only"), ephemeral=True)
            return

        guild = interaction.guild
        current_config = get_explore_server(guild.id)

        if not enabled:
            _update_explore_server_config(guild.id, require_join=False)
            await interaction.response.send_message(t("explore.msg.require_join_disabled"))
            return

        resolved_link, error_message, created_link = await _resolve_explore_require_join_invite_link(
            guild,
            invite_link,
            fallback_invite_link=current_config.get("invite_link"),
        )
        if not resolved_link:
            await interaction.response.send_message(error_message or t("explore.err.cannot_set_require_join"), ephemeral=True)
            return

        _update_explore_server_config(
            guild.id,
            require_join=True,
            invite_link=resolved_link,
        )
        source_text = t("explore.value.invite_auto_created") if created_link else t("explore.value.invite_provided")
        await interaction.response.send_message(
            t("explore.msg.require_join_enabled", source_text=source_text, link=resolved_link)
        )

    @app_commands.command(name=app_commands.locale_str("chat-channel", i18n_key="cmd.explore.explore_settings.chat_channel.name"), description=app_commands.locale_str("Set the Discord text channel bridged to the Explore chat", i18n_key="cmd.explore.explore_settings.chat_channel.desc"))
    async def chat_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ):
        if interaction.guild is None:
            await interaction.response.send_message(t("explore.err.guild_only"), ephemeral=True)
            return

        if channel is None:
            set_server_config(interaction.guild.id, CHAT_CHANNEL_CONFIG_KEY, None)
            await interaction.response.send_message(t("explore.msg.chat_bridge_disabled"))
            return

        bot_member = _get_explore_bot_member(interaction.guild)
        if bot_member is not None:
            perms = channel.permissions_for(bot_member)
            if not (perms.view_channel and perms.send_messages):
                await interaction.response.send_message(
                    t("explore.err.no_channel_permission", channel=channel.mention),
                    ephemeral=True,
                )
                return

        set_server_config(interaction.guild.id, CHAT_CHANNEL_CONFIG_KEY, str(channel.id))
        await interaction.response.send_message(
            t("explore.msg.chat_bridge_set", channel=channel.mention)
        )

    @app_commands.command(name=app_commands.locale_str("status-channel", i18n_key="cmd.explore.explore_settings.status_channel.name"), description=app_commands.locale_str("Keep a message showing who is in the Explore space in a channel", i18n_key="cmd.explore.explore_settings.status_channel.desc"))
    async def status_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ):
        if interaction.guild is None:
            await interaction.response.send_message(t("explore.err.guild_only"), ephemeral=True)
            return
        guild = interaction.guild

        if channel is None:
            await interaction.response.defer()
            if not await _delete_status_message(guild.id):
                await interaction.followup.send(t("explore.err.save_failed"), ephemeral=True)
                return
            await interaction.followup.send(t("explore.msg.status_message_disabled"))
            return

        if not get_explore_server(guild.id).get("enabled"):
            await interaction.response.send_message(t("explore.err.status_needs_enabled"), ephemeral=True)
            return
        bot_member = _get_explore_bot_member(guild)
        if bot_member is not None:
            perms = channel.permissions_for(bot_member)
            if not (perms.view_channel and perms.send_messages and perms.embed_links):
                await interaction.response.send_message(
                    t("explore.err.no_status_channel_permission", channel=channel.mention),
                    ephemeral=True,
                )
                return

        await interaction.response.defer()
        if not await post_status_message(guild, channel):
            await interaction.followup.send(t("explore.err.status_send_failed", channel=channel.mention))
            return
        await interaction.followup.send(t("explore.msg.status_message_set", channel=channel.mention))

    @app_commands.command(name=app_commands.locale_str("weekly-recap", i18n_key="cmd.explore.explore_settings.weekly_recap.name"), description=app_commands.locale_str("Post a recap of the Explore space in a channel every week", i18n_key="cmd.explore.explore_settings.weekly_recap.desc"))
    @app_commands.describe(
        channel=app_commands.locale_str("Where to post it; leave empty to turn it off", i18n_key="cmd.explore.explore_settings.weekly_recap.param.channel"),
        preview=app_commands.locale_str("Only show you this week's recap so far (changes nothing)", i18n_key="cmd.explore.explore_settings.weekly_recap.param.preview"),
    )
    async def weekly_recap(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        preview: bool = False,
    ):
        if interaction.guild is None:
            await interaction.response.send_message(t("explore.err.guild_only"), ephemeral=True)
            return
        guild = interaction.guild
        if preview:
            # 只給下指令的人看（用伺服器的語言，和貼出去的一樣）；不改設定
            await interaction.response.defer(ephemeral=True)
            current = await asyncio.to_thread(get_server_config, guild.id, WEEKLY_RECAP_CONFIG_KEY, None)
            current = current if isinstance(current, dict) else {}
            _stored, embed = await _weekly_recap_render(guild, current, time.time())
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        if channel is not None and not get_explore_server(guild.id).get("enabled"):
            await interaction.response.send_message(t("explore.err.status_needs_enabled"), ephemeral=True)
            return
        bot_member = _get_explore_bot_member(guild) if channel is not None else None
        if bot_member is not None:
            perms = channel.permissions_for(bot_member)
            if not (perms.view_channel and perms.send_messages and perms.embed_links):
                await interaction.response.send_message(
                    t("explore.err.no_status_channel_permission", channel=channel.mention),
                    ephemeral=True,
                )
                return

        await interaction.response.defer()
        async with _announcement_lock(guild.id, WEEKLY_RECAP_CONFIG_KEY):
            now = time.time()
            entry = None
            if channel is not None:
                current = await asyncio.to_thread(get_server_config, guild.id, WEEKLY_RECAP_CONFIG_KEY, None)
                if isinstance(current, dict) and current.get("channel_id"):
                    entry = {**current, "channel_id": str(channel.id)}
                else:
                    entry = {"channel_id": str(channel.id), **await asyncio.to_thread(_weekly_recap_baseline, guild.id, now)}
            saved = await _save_announcement_config(guild.id, WEEKLY_RECAP_CONFIG_KEY, entry)
        if not saved:
            await interaction.followup.send(t("explore.err.save_failed"), ephemeral=True)
            return
        if channel is None:
            await interaction.followup.send(t("explore.msg.weekly_recap_disabled"))
            return
        next_at = weekly_recap_boundary(now) + WEEKLY_RECAP_PERIOD_SECONDS
        await interaction.followup.send(
            t("explore.msg.weekly_recap_set", channel=channel.mention, time=f"<t:{int(next_at)}:F>")
        )

    banned_words = app_commands.Group(name=app_commands.locale_str("banned-words", i18n_key="cmd.explore.banned_words.root.name"), description=app_commands.locale_str("Manage custom banned words for the Explore chat", i18n_key="cmd.explore.banned_words.root.desc"))

    @banned_words.command(name=app_commands.locale_str("add", i18n_key="cmd.explore.banned_words.add.name"), description=app_commands.locale_str("Add a custom banned word", i18n_key="cmd.explore.banned_words.add.desc"))
    async def banned_words_add(self, interaction: discord.Interaction, word: str):
        if interaction.guild is None:
            await interaction.response.send_message(t("explore.err.guild_only"), ephemeral=True)
            return
        word = word.strip()
        if not word or len(word) > 50:
            await interaction.response.send_message(t("explore.err.banned_word_length"), ephemeral=True)
            return
        words = _get_guild_banned_words(str(interaction.guild.id))
        if word.lower() in {w.lower() for w in words}:
            await interaction.response.send_message(t("explore.err.banned_word_exists", word=word), ephemeral=True)
            return
        if len(words) >= 100:
            await interaction.response.send_message(t("explore.err.banned_word_limit"), ephemeral=True)
            return
        words.append(word)
        set_server_config(interaction.guild.id, CHAT_BLOCKLIST_CONFIG_KEY, words)
        await interaction.response.send_message(t("explore.msg.banned_word_added", word=word, count=len(words)), ephemeral=True)

    @banned_words.command(name=app_commands.locale_str("remove", i18n_key="cmd.explore.banned_words.remove.name"), description=app_commands.locale_str("Remove a custom banned word", i18n_key="cmd.explore.banned_words.remove.desc"))
    async def banned_words_remove(self, interaction: discord.Interaction, word: str):
        if interaction.guild is None:
            await interaction.response.send_message(t("explore.err.guild_only"), ephemeral=True)
            return
        word = word.strip()
        words = _get_guild_banned_words(str(interaction.guild.id))
        remaining = [w for w in words if w.lower() != word.lower()]
        if len(remaining) == len(words):
            await interaction.response.send_message(t("explore.err.banned_word_not_found", word=word), ephemeral=True)
            return
        set_server_config(interaction.guild.id, CHAT_BLOCKLIST_CONFIG_KEY, remaining)
        await interaction.response.send_message(t("explore.msg.banned_word_removed", word=word, count=len(remaining)), ephemeral=True)

    @banned_words.command(name=app_commands.locale_str("list", i18n_key="cmd.explore.banned_words.list.name"), description=app_commands.locale_str("List all custom banned words", i18n_key="cmd.explore.banned_words.list.desc"))
    async def banned_words_list(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message(t("explore.err.guild_only"), ephemeral=True)
            return
        words = _get_guild_banned_words(str(interaction.guild.id))
        if not words:
            await interaction.response.send_message(t("explore.value.no_custom_banned_words"), ephemeral=True)
            return
        joined = t("common.list.sep").join(f"`{w}`" for w in words[:100])
        await interaction.response.send_message(t("explore.msg.banned_word_list", count=len(words), words=joined), ephemeral=True)

init_db()

asyncio.run(bot.add_cog(ExplorerCommands(bot)))
