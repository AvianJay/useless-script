"""音樂 Rich Presence（實驗性）：把使用者跟著 Bot 收聽的歌曲顯示在他自己的 Discord 活動狀態。

這是 Discord 尚未公開的整合方式（Headless Session HTTP API），可能隨時被變更或停用：

- 授權：OAuth2 Device Authorization，明確要求 ``identify sdk.social_layer_presence``，
  並驗證授權範圍、應用程式 ID，以及授權帳號必須是按下按鈕的本人。
- 活動：``POST /users/@me/headless-sessions``（帶 token 即更新同一個 session），
  ``POST /users/@me/headless-sessions/delete`` 刪除；session 約 20 分鐘後自動過期，靠 keepalive 延續。
- 不使用原生 Social SDK、C++ worker 或額外的 Gateway 連線，全部是 aiohttp 非同步 HTTP。

Music.py 只呼叫同步掛鉤（update_guild / note_voice_state / offer_intro），這些掛鉤只記錄狀態並排程；
網路請求由固定數量的背景 worker 處理，所以永遠不會在持有伺服器播放鎖時等待 Presence API，
請求失敗也不會影響播放。

設定、資料處理與部署方式見 README.MusicPresence.md。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Iterable, Optional

import aiohttp
import discord

import i18n
from i18n import t

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except Exception:  # pragma: no cover - 沒有 cryptography 時整個功能停用，不會退回明文保存
    AESGCM = None

try:
    from logger import log as _bot_log
except Exception:  # pragma: no cover
    _bot_log = None


LOG_MODULE = "MusicPresence"
API_BASE = "https://discord.com/api/v10"
USER_AGENT = "DiscordBot (music-presence, 1.0)"
REQUIRED_SCOPES = ("identify", "sdk.social_layer_presence")
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"
ENCRYPTION_KEY_ENV = "MUSIC_PRESENCE_ENCRYPTION_KEY"
COMMAND_GROUP = "music-presence"
COMMAND_SUBS = ("link", "status", "disconnect", "enable", "disable")

# Headless Session 約 20 分鐘後會被 Discord 自動刪除（discord-userdoccers），keepalive 必須比它短
HEADLESS_SESSION_TTL_SECONDS = 20 * 60
DEFAULT_KEEPALIVE_SECONDS = 10 * 60
MIN_KEEPALIVE_SECONDS = 60
MAX_KEEPALIVE_SECONDS = HEADLESS_SESSION_TTL_SECONDS - 2 * 60
KEEPALIVE_TICK_SECONDS = 30

REQUEST_TIMEOUT_SECONDS = 10
DEFAULT_MAX_CONCURRENCY = 4
MAX_CONCURRENCY_LIMIT = 16

# 更新節流：事件先 debounce 合併，同一人兩次請求至少間隔 MIN_UPDATE_INTERVAL
UPDATE_DEBOUNCE_SECONDS = 1.5
MIN_UPDATE_INTERVAL_SECONDS = 4.0
# Lavalink 約每 5 秒回報一次播放位置；換歌、seek、變速後過一陣子再用真實位置校正一次
SETTLE_DELAY_SECONDS = 7.0
TIMESTAMP_TOLERANCE_MS = 3000
MAX_PUSH_ATTEMPTS = 6
# payload 降級：0 完整、1 去掉 status_display_type 與連結、2 去掉圖片、3 去掉時間戳
MAX_PAYLOAD_LEVEL = 3
PAYLOAD_LEVEL_GLOBAL_AFTER = 3

BACKOFF_BASE_SECONDS = 15
BACKOFF_MAX_SECONDS = 10 * 60
CIRCUIT_SECONDS = 30 * 60
ENDPOINT_GONE_SECONDS = 6 * 60 * 60
RUNTIME_PRUNE_AFTER_SECONDS = 10 * 60

TOKEN_REFRESH_MARGIN_SECONDS = 60 * 60
DEFAULT_TOKEN_LIFETIME_SECONDS = 7 * 24 * 60 * 60
PERMANENT_REFRESH_ERRORS = frozenset({"invalid_grant", "invalid_scope"})
CLIENT_AUTH_ERRORS = frozenset({"invalid_client", "unauthorized_client"})

DEVICE_FLOW_MAX_SECONDS = 15 * 60
DEVICE_FLOW_DEFAULT_SECONDS = 5 * 60
DEVICE_MIN_INTERVAL_SECONDS = 1.0
DEVICE_DEFAULT_INTERVAL_SECONDS = 5.0
DEVICE_SLOW_DOWN_STEP_SECONDS = 5.0
MAX_PENDING_AUTHORIZATIONS = 50

INTRO_BATCH_DELAY_SECONDS = 4.0
INTRO_GUILD_COOLDOWN_SECONDS = 10 * 60
SHUTDOWN_CLEANUP_TIMEOUT_SECONDS = 8.0
MENTION_CACHE_SECONDS = 60 * 60

ACTIVITY_PLATFORM = "desktop"
STATUS_DISPLAY_DETAILS = 2
ACTIVITY_TEXT_LIMIT = 128
ACTIVITY_URL_LIMIT = 256
ACTIVITY_IMAGE_LIMIT = 313
LINK_BUTTON_URL_LIMIT = 512

COLOR_PRESENCE = 0x5865F2
COLOR_SUCCESS = 0x2ECC71
COLOR_WARN = 0xE67E22

STATE_IDLE = "idle"
STATE_PLAYING = "playing"
STATE_PAUSED = "paused"

STATUS_UNLINKED = "unlinked"
STATUS_LINKED = "linked"
STATUS_RECONNECT = "needs_reconnect"

REVOKE_MODES = ("separate_app_only", "always", "never")

RESULT_KEYS = {
    "app_mismatch": "music.presence.result.app_mismatch",
    "busy": "music.presence.err.busy",
    "cancelled": "music.presence.result.cancelled",
    "denied": "music.presence.result.denied",
    "error": "music.presence.result.error",
    "expired": "music.presence.result.expired",
    "mismatch": "music.presence.result.mismatch",
    "scope_missing": "music.presence.result.scope_missing",
    "start_failed": "music.presence.err.start_failed",
    "unavailable": "music.presence.err.unavailable",
}
RETRYABLE_OUTCOMES = frozenset({"busy", "denied", "error", "expired", "mismatch", "scope_missing", "start_failed"})


# ========== 小工具 ==========

# 存取權杖、refresh token、headless session token、device code 都是長串英數字；
# 寫進 log 前一律遮掉，Discord ID（17–20 位數字）不受影響
_SECRETISH_RE = re.compile(r"[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-.]{8,}|[A-Za-z0-9_\-]{28,}")


def redact(text: Any) -> str:
    return _SECRETISH_RE.sub("[redacted]", str(text))


def _log(message: str, *, level: int = logging.INFO) -> None:
    """Presence 的 log 只送到 Bot 的後台，不帶 guild（避免出現在伺服器的 log 頻道），也不含權杖。"""
    text = redact(message)
    if _bot_log is not None:
        try:
            _bot_log(text, level=level, module_name=LOG_MODULE)
            return
        except Exception:
            pass
    logging.getLogger("music_presence").log(level, text)


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if number != number or number in (float("inf"), float("-inf")):
        return default
    return number


def clip_text(value: Any, limit: int = ACTIVITY_TEXT_LIMIT) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _pad(text: str) -> str:
    # 活動文字至少要 2 個字元；單字元的標題補一個零寬空白
    return text + chr(0x200B) if len(text) == 1 else text


def presence_url(value: Any, limit: int) -> Optional[str]:
    if not isinstance(value, str) or not value.startswith(("https://", "http://")):
        return None
    if len(value) > limit or not value.isascii() or any(character.isspace() for character in value):
        return None
    return value


def scope_set(value: Any) -> frozenset:
    if isinstance(value, str):
        return frozenset(value.split())
    if isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(str(item) for item in value)
    return frozenset()


def has_required_scopes(scopes: Iterable[str]) -> bool:
    return set(REQUIRED_SCOPES) <= set(scopes)


def parse_iso_ms(value: Any) -> Optional[int]:
    """ISO 8601 時間（LISTEN.moe 的 startTime）-> Unix 毫秒。"""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp() * 1000)


def timestamps_close(previous: Optional[tuple], current: Optional[tuple], tolerance: int = TIMESTAMP_TOLERANCE_MS) -> bool:
    if previous is None or current is None:
        return previous is None and current is None
    if abs(previous[0] - current[0]) > tolerance:
        return False
    if previous[1] is None or current[1] is None:
        return previous[1] is None and current[1] is None
    return abs(previous[1] - current[1]) <= tolerance


# ========== 加密 ==========

class CredentialError(Exception):
    """憑證無法解密或格式錯誤（例如加密金鑰換了）。"""


class CredentialCipher:
    """AES-256-GCM；associated data 綁定使用者 ID 與用途，資料列之間不能互換。"""

    VERSION = b"\x01"
    NONCE_SIZE = 12

    def __init__(self, key: bytes):
        if AESGCM is None:
            raise CredentialError("cryptography is not installed")
        if len(key) != 32:
            raise CredentialError("the encryption key must be 32 bytes")
        self._aead = AESGCM(key)

    @staticmethod
    def decode_key(raw: Any) -> Optional[bytes]:
        if not isinstance(raw, str) or not raw.strip():
            return None
        value = raw.strip()
        try:
            key = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        except ValueError:
            return None
        return key if len(key) == 32 else None

    @staticmethod
    def _aad(user_id: int, purpose: str) -> bytes:
        return f"music-presence:{purpose}:{int(user_id)}".encode()

    def encrypt(self, data: dict, *, user_id: int, purpose: str) -> bytes:
        nonce = os.urandom(self.NONCE_SIZE)
        plaintext = json.dumps(data, separators=(",", ":")).encode()
        return self.VERSION + nonce + self._aead.encrypt(nonce, plaintext, self._aad(user_id, purpose))

    def decrypt(self, blob: Any, *, user_id: int, purpose: str) -> dict:
        if not isinstance(blob, (bytes, bytearray, memoryview)):
            raise CredentialError("missing ciphertext")
        blob = bytes(blob)
        if len(blob) < 1 + self.NONCE_SIZE + 16 or blob[:1] != self.VERSION:
            raise CredentialError("unknown ciphertext format")
        nonce = blob[1:1 + self.NONCE_SIZE]
        try:
            plaintext = self._aead.decrypt(nonce, blob[1 + self.NONCE_SIZE:], self._aad(user_id, purpose))
        except Exception:
            raise CredentialError("decryption failed") from None
        try:
            data = json.loads(plaintext)
        except ValueError:
            raise CredentialError("corrupt payload") from None
        if not isinstance(data, dict):
            raise CredentialError("corrupt payload")
        return data


# ========== 儲存 ==========

@dataclass
class PresenceRecord:
    """記憶體中的索引（不含憑證）：連結狀態、個人開關、是否看過介紹。"""
    user_id: int
    status: str = STATUS_UNLINKED
    enabled: bool = True
    intro_shown: bool = False
    credential_version: int = 0


class PresenceStore:
    """獨立資料表，不與網站 OAuth、user_data 或伺服器設定混用；憑證欄位只存密文。"""

    TABLE = "music_presence_users"

    def __init__(self, db_path: str):
        self.db_path = db_path

    def _connect(self):
        return closing(sqlite3.connect(self.db_path, timeout=10))

    def init(self) -> None:
        with self._connect() as conn, conn:
            conn.execute(f"""
                CREATE TABLE IF NOT EXISTS {self.TABLE} (
                    user_id INTEGER PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT '{STATUS_UNLINKED}',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    intro_shown_at REAL,
                    application_id TEXT,
                    scopes TEXT,
                    credentials BLOB,
                    expires_at REAL,
                    credential_version INTEGER NOT NULL DEFAULT 0,
                    session_token BLOB,
                    reconnect_reason TEXT,
                    reconnect_notified_at REAL,
                    linked_at REAL,
                    updated_at REAL NOT NULL
                )
            """)

    def _ensure_row(self, conn, user_id: int, now: float) -> None:
        conn.execute(f"INSERT OR IGNORE INTO {self.TABLE} (user_id, updated_at) VALUES (?, ?)", (user_id, now))

    def load_index(self) -> dict[int, PresenceRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT user_id, status, enabled, intro_shown_at, credential_version FROM {self.TABLE}"
            ).fetchall()
        return {
            int(user_id): PresenceRecord(
                user_id=int(user_id),
                status=status or STATUS_UNLINKED,
                enabled=bool(enabled),
                intro_shown=intro is not None,
                credential_version=int(version or 0),
            )
            for user_id, status, enabled, intro, version in rows
        }

    def load_record(self, user_id: int) -> Optional[PresenceRecord]:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT status, enabled, intro_shown_at, credential_version FROM {self.TABLE} WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if row is None:
            return None
        return PresenceRecord(user_id, row[0] or STATUS_UNLINKED, bool(row[1]), row[2] is not None, int(row[3] or 0))

    def claim_intro(self, user_ids: Iterable[int], now: float) -> list[int]:
        """原子地標記「已看過介紹」，只回傳這次真的搶到的人（跨伺服器、並行與重啟都不會重複）。"""
        claimed = []
        with self._connect() as conn, conn:
            for user_id in user_ids:
                self._ensure_row(conn, user_id, now)
                cursor = conn.execute(
                    f"UPDATE {self.TABLE} SET intro_shown_at = ?, updated_at = ? "
                    "WHERE user_id = ? AND intro_shown_at IS NULL",
                    (now, now, user_id),
                )
                if cursor.rowcount:
                    claimed.append(user_id)
        return claimed

    def release_intro(self, user_ids: Iterable[int], now: float) -> None:
        with self._connect() as conn, conn:
            conn.executemany(
                f"UPDATE {self.TABLE} SET intro_shown_at = NULL, updated_at = ? WHERE user_id = ? AND status = ?",
                [(now, user_id, STATUS_UNLINKED) for user_id in user_ids],
            )

    def set_enabled(self, user_id: int, enabled: bool, now: float) -> None:
        with self._connect() as conn, conn:
            self._ensure_row(conn, user_id, now)
            conn.execute(
                f"UPDATE {self.TABLE} SET enabled = ?, updated_at = ? WHERE user_id = ?",
                (1 if enabled else 0, now, user_id),
            )

    def save_link(self, user_id: int, *, credentials: bytes, application_id: str, scopes: str, expires_at: float, now: float) -> int:
        with self._connect() as conn, conn:
            self._ensure_row(conn, user_id, now)
            conn.execute(
                f"""UPDATE {self.TABLE} SET status = ?, enabled = 1, application_id = ?, scopes = ?,
                    credentials = ?, expires_at = ?, credential_version = credential_version + 1,
                    reconnect_reason = NULL, reconnect_notified_at = NULL, linked_at = ?,
                    intro_shown_at = COALESCE(intro_shown_at, ?), updated_at = ?
                    WHERE user_id = ?""",
                (STATUS_LINKED, application_id, scopes, credentials, expires_at, now, now, now, user_id),
            )
            row = conn.execute(f"SELECT credential_version FROM {self.TABLE} WHERE user_id = ?", (user_id,)).fetchone()
        return int(row[0])

    def load_credentials(self, user_id: int) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT status, credentials, credential_version, expires_at FROM {self.TABLE} WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if row is None:
            return None
        return {"status": row[0], "credentials": row[1], "version": int(row[2] or 0), "expires_at": row[3]}

    def rotate_credentials(self, user_id: int, *, expected_version: int, credentials: bytes, scopes: str, expires_at: float, now: float) -> Optional[int]:
        """refresh 後原子地寫入新的權杖（Discord 會輪替 refresh token）；版本不符代表期間被解除或重新連結。"""
        with self._connect() as conn, conn:
            cursor = conn.execute(
                f"""UPDATE {self.TABLE} SET credentials = ?, scopes = ?, expires_at = ?,
                    credential_version = credential_version + 1, updated_at = ?
                    WHERE user_id = ? AND credential_version = ? AND status = ?""",
                (credentials, scopes, expires_at, now, user_id, expected_version, STATUS_LINKED),
            )
            if cursor.rowcount != 1:
                return None
        return expected_version + 1

    def mark_needs_reconnect(self, user_id: int, *, expected_version: int, reason: str, now: float) -> bool:
        with self._connect() as conn, conn:
            cursor = conn.execute(
                f"""UPDATE {self.TABLE} SET status = ?, credentials = NULL, session_token = NULL, expires_at = NULL,
                    reconnect_reason = ?, updated_at = ?
                    WHERE user_id = ? AND status = ? AND credential_version = ?""",
                (STATUS_RECONNECT, reason, now, user_id, STATUS_LINKED, expected_version),
            )
            return cursor.rowcount == 1

    def claim_reconnect_notice(self, user_id: int, now: float) -> bool:
        with self._connect() as conn, conn:
            cursor = conn.execute(
                f"UPDATE {self.TABLE} SET reconnect_notified_at = ?, updated_at = ? "
                "WHERE user_id = ? AND status = ? AND reconnect_notified_at IS NULL",
                (now, now, user_id, STATUS_RECONNECT),
            )
            return cursor.rowcount == 1

    def clear_link(self, user_id: int, now: float) -> None:
        with self._connect() as conn, conn:
            conn.execute(
                f"""UPDATE {self.TABLE} SET status = ?, enabled = 1, application_id = NULL, scopes = NULL,
                    credentials = NULL, expires_at = NULL, session_token = NULL, reconnect_reason = NULL,
                    reconnect_notified_at = NULL, linked_at = NULL,
                    credential_version = credential_version + 1, updated_at = ?
                    WHERE user_id = ?""",
                (STATUS_UNLINKED, now, user_id),
            )

    def save_session_token(self, user_id: int, blob: Optional[bytes], now: float) -> None:
        with self._connect() as conn, conn:
            conn.execute(
                f"UPDATE {self.TABLE} SET session_token = ?, updated_at = ? WHERE user_id = ? AND status = ?",
                (blob, now, user_id, STATUS_LINKED),
            )

    def load_session_token(self, user_id: int) -> Optional[bytes]:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT session_token FROM {self.TABLE} WHERE user_id = ? AND status = ?",
                (user_id, STATUS_LINKED),
            ).fetchone()
        return row[0] if row is not None else None


# ========== HTTP ==========

@dataclass
class APIResult:
    status: int                      # 0 = 網路錯誤或逾時
    data: Any = None
    retry_after: float = 0.0
    is_global: bool = False
    network_error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def temporary(self) -> bool:
        return self.status == 0 or self.status >= 500

    @property
    def oauth_error(self) -> Optional[str]:
        value = self.data.get("error") if isinstance(self.data, dict) else None
        return value if isinstance(value, str) else None

    @property
    def api_code(self) -> Optional[int]:
        value = self.data.get("code") if isinstance(self.data, dict) else None
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def describe(self) -> str:
        """給 log 用的安全描述：只有狀態碼與錯誤代碼，不含請求內容或權杖。"""
        if self.status == 0:
            return f"network error ({self.network_error or 'unknown'})"
        parts = [f"HTTP {self.status}"]
        if self.oauth_error:
            parts.append(self.oauth_error)
        if self.api_code is not None:
            parts.append(f"code {self.api_code}")
        message = self.data.get("message") if isinstance(self.data, dict) else None
        if isinstance(message, str) and message:
            parts.append(message[:120])
        return redact(" | ".join(parts))


def bad_request_kind(result: APIResult) -> str:
    """400 是 payload 被拒、session token 失效，還是無法判斷。"""
    errors = result.data.get("errors") if isinstance(result.data, dict) else None
    if isinstance(errors, dict):
        if "token" in errors:
            return "token"
        if "activities" in errors:
            return "payload"
    return "unknown"


Transport = Callable[..., Awaitable[tuple[int, dict, bytes]]]


class PresenceHTTP:
    """aiohttp 包裝：逾時、全域 429、併發上限；每個事件迴圈各自的 session（關機任務可能在新的 loop 執行）。"""

    def __init__(self, *, api_base: str = API_BASE, timeout: float = REQUEST_TIMEOUT_SECONDS,
                 max_concurrency: int = DEFAULT_MAX_CONCURRENCY, transport: Optional[Transport] = None,
                 clock: Callable[[], float] = time.monotonic):
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout
        self.max_concurrency = max(1, int(max_concurrency))
        self.transport: Transport = transport or self._aiohttp_transport
        self._clock = clock
        self._global_not_before = 0.0
        self._session: Optional[aiohttp.ClientSession] = None
        self._session_loop = None
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._semaphore_loop = None

    def set_max_concurrency(self, value: int) -> None:
        self.max_concurrency = max(1, int(value))
        self._semaphore = None

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._semaphore_loop is not loop:
            self._semaphore = asyncio.Semaphore(self.max_concurrency)
            self._semaphore_loop = loop
        return self._semaphore

    async def _get_session(self) -> aiohttp.ClientSession:
        loop = asyncio.get_running_loop()
        if self._session is None or self._session.closed or self._session_loop is not loop:
            self._session = aiohttp.ClientSession(headers={"User-Agent": USER_AGENT})
            self._session_loop = loop
        return self._session

    async def _aiohttp_transport(self, method: str, url: str, *, headers: dict, json_body: Any, form: Optional[dict], auth) -> tuple[int, dict, bytes]:
        session = await self._get_session()
        async with session.request(
            method,
            url,
            headers=headers,
            json=json_body,
            data=form,
            auth=auth,
            timeout=aiohttp.ClientTimeout(total=self.timeout),
            allow_redirects=False,
        ) as response:
            body = await response.read()
            return response.status, dict(response.headers), body

    async def request(self, method: str, path: str, *, bearer: Optional[str] = None,
                      basic: Optional[tuple[str, str]] = None, json_body: Any = None,
                      form: Optional[dict] = None) -> APIResult:
        remaining = self._global_not_before - self._clock()
        if remaining > 0:
            return APIResult(429, retry_after=remaining, is_global=True)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        auth = aiohttp.BasicAuth(basic[0], basic[1]) if basic else None
        try:
            async with self._get_semaphore():
                status, response_headers, body = await asyncio.wait_for(
                    self.transport(method, self.api_base + path, headers=headers, json_body=json_body, form=form, auth=auth),
                    timeout=self.timeout + 2,
                )
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            return APIResult(0, network_error="timeout")
        except (aiohttp.ClientError, OSError, ValueError) as e:
            return APIResult(0, network_error=type(e).__name__)
        data = None
        if body:
            try:
                data = json.loads(body)
            except ValueError:
                data = None
        result = APIResult(int(status), data)
        lowered = {str(key).lower(): value for key, value in (response_headers or {}).items()}
        if result.status == 429:
            retry_after = _safe_float(data.get("retry_after") if isinstance(data, dict) else None, 0.0)
            if retry_after <= 0:
                retry_after = _safe_float(lowered.get("retry-after"), 1.0)
            result.retry_after = max(0.5, min(retry_after, 3600.0))
            result.is_global = bool(isinstance(data, dict) and data.get("global")) or lowered.get("x-ratelimit-scope") == "global"
            if result.is_global:
                self._global_not_before = max(self._global_not_before, self._clock() + result.retry_after)
        elif str(lowered.get("x-ratelimit-remaining", "")) == "0":
            result.retry_after = max(0.0, min(_safe_float(lowered.get("x-ratelimit-reset-after"), 0.0), 3600.0))
        return result

    async def close(self) -> None:
        session, loop = self._session, self._session_loop
        self._session = None
        self._session_loop = None
        if session is None or session.closed:
            return
        try:
            if loop is asyncio.get_running_loop():
                await session.close()
        except Exception:
            pass


class PresenceAPI:
    """Discord 端點；機密 client 用 HTTP Basic，沒有 secret 時以 public client 帶 client_id。"""

    def __init__(self, http: PresenceHTTP, client_credentials: Callable[[], tuple[str, Optional[str]]]):
        self.http = http
        self._client_credentials = client_credentials

    def _client_auth(self, form: dict) -> tuple[dict, Optional[tuple[str, str]]]:
        client_id, secret = self._client_credentials()
        if secret:
            return form, (client_id, secret)
        return {**form, "client_id": client_id}, None

    async def device_authorize(self, scope: str) -> APIResult:
        form, basic = self._client_auth({"scope": scope})
        return await self.http.request("POST", "/oauth2/device/authorize", form=form, basic=basic)

    async def exchange_device_code(self, device_code: str) -> APIResult:
        form, basic = self._client_auth({"grant_type": DEVICE_GRANT_TYPE, "device_code": device_code})
        return await self.http.request("POST", "/oauth2/token", form=form, basic=basic)

    async def refresh(self, refresh_token: str) -> APIResult:
        form, basic = self._client_auth({"grant_type": "refresh_token", "refresh_token": refresh_token})
        return await self.http.request("POST", "/oauth2/token", form=form, basic=basic)

    async def revoke(self, token: str, token_type_hint: str) -> APIResult:
        form, basic = self._client_auth({"token": token, "token_type_hint": token_type_hint})
        return await self.http.request("POST", "/oauth2/token/revoke", form=form, basic=basic)

    async def oauth_me(self, access_token: str) -> APIResult:
        return await self.http.request("GET", "/oauth2/@me", bearer=access_token)

    async def users_me(self, access_token: str) -> APIResult:
        return await self.http.request("GET", "/users/@me", bearer=access_token)

    async def update_session(self, access_token: str, activity: dict, session_token: Optional[str] = None) -> APIResult:
        body: dict[str, Any] = {"activities": [activity]}
        if session_token:
            body["token"] = session_token
        return await self.http.request("POST", "/users/@me/headless-sessions", bearer=access_token, json_body=body)

    async def delete_session(self, access_token: str, session_token: Optional[str] = None) -> APIResult:
        body = {"token": session_token} if session_token else {}
        return await self.http.request("POST", "/users/@me/headless-sessions/delete", bearer=access_token, json_body=body)


# ========== 播放狀態與活動內容 ==========

@dataclass(frozen=True)
class PlaybackSnapshot:
    """Music.py 在事件當下擷取的播放狀態（不可變）；listeners 是頻道內沒有拒聽的真人。"""
    guild_id: int
    listeners: frozenset = frozenset()
    state: str = STATE_IDLE
    title: str = ""
    artist: str = ""
    album: str = ""
    url: Optional[str] = None
    artwork: Optional[str] = None
    source: Optional[str] = None
    length_ms: int = 0
    position_ms: int = 0
    rate: float = 1.0
    is_stream: bool = False
    station: Optional[str] = None
    radio_started_at_ms: Optional[int] = None
    captured_at: float = field(default_factory=time.time)

    @property
    def active(self) -> bool:
        return self.state in (STATE_PLAYING, STATE_PAUSED)


@dataclass(frozen=True)
class ActivityPlan:
    guild_id: int
    key: tuple                                  # 不含時間戳的內容指紋
    timestamps: Optional[tuple]                 # (start_ms, end_ms 或 None)
    details: str
    state: str = ""
    details_url: Optional[str] = None
    large_image: Optional[str] = None
    large_text: str = ""
    small_image: Optional[str] = None
    small_text: str = ""


def plan_activity(snapshot: PlaybackSnapshot, *, locale: str, bot_image: Optional[str] = None,
                  bot_text: str = "") -> Optional[ActivityPlan]:
    """把播放狀態轉成活動內容。暫停時不給時間戳；直播與電台不顯示會誤導人的倒數。

    大圖是歌曲封面、滑過去顯示收聽人數；小圖是 Bot 頭像與 ``名稱#標籤``。
    沒有封面時改用 Bot 頭像當大圖（只有小圖時 Discord 不會顯示）。
    """
    if not snapshot.active:
        return None
    paused = snapshot.state == STATE_PAUSED
    radio = bool(snapshot.station)
    station = clip_text(snapshot.station or "", 60)
    details = clip_text(snapshot.title) or (clip_text(station) if radio else "")
    if not details:
        return None
    artist = clip_text(snapshot.artist, 80)
    with i18n.use_locale(locale):
        if radio:
            state = (
                t("music.presence.activity.radio", artist=artist, station=station)
                if artist else t("music.presence.activity.radio_plain", station=station)
            )
        else:
            state = artist or clip_text(snapshot.source or "")
        if paused:
            state = t("music.presence.activity.paused", state=state) if state else t("music.presence.activity.paused_plain")
        listeners = len(snapshot.listeners)
        listening = t("music.presence.activity.listeners", count=listeners) if listeners else ""
    state = clip_text(state)

    timestamps = None
    captured_ms = int(snapshot.captured_at * 1000)
    rate = snapshot.rate if snapshot.rate and snapshot.rate > 0 else 1.0
    if not paused:
        if radio:
            started = snapshot.radio_started_at_ms
            if started and snapshot.length_ms > 0 and started + snapshot.length_ms > captured_ms:
                timestamps = (int(started), int(started + snapshot.length_ms))
        elif snapshot.is_stream:
            timestamps = (int(captured_ms - max(0, snapshot.position_ms) / rate), None)
        elif snapshot.length_ms > 0:
            start = int(captured_ms - max(0, snapshot.position_ms) / rate)
            timestamps = (start, int(start + snapshot.length_ms / rate))

    details_url = presence_url(snapshot.url, ACTIVITY_URL_LIMIT)
    artwork = presence_url(snapshot.artwork, ACTIVITY_IMAGE_LIMIT)
    bot_image = presence_url(bot_image, ACTIVITY_IMAGE_LIMIT)
    large_text = clip_text(listening or snapshot.album or snapshot.source or (station if radio else ""))
    small_image, small_text = None, ""
    if artwork:
        large_image = artwork
        if bot_image:
            small_image, small_text = bot_image, clip_text(bot_text)
    else:
        large_image = bot_image
    key = (details, state, details_url, large_image, large_text, small_image, small_text, paused, radio)
    return ActivityPlan(
        guild_id=snapshot.guild_id,
        key=key,
        timestamps=timestamps,
        details=details,
        state=state,
        details_url=details_url,
        large_image=large_image,
        large_text=large_text,
        small_image=small_image,
        small_text=small_text,
    )


def render_activity(plan: ActivityPlan, *, level: int, application_id: Any, name: str, activity_type: int) -> dict:
    """依降級層級產生 payload；不會捏造資產 ID，圖片只用 Discord 會代理的 https 網址。"""
    activity: dict[str, Any] = {
        "type": int(activity_type),
        "name": _pad(clip_text(name) or "Music"),
        "application_id": str(application_id),
        "platform": ACTIVITY_PLATFORM,
        "details": _pad(plan.details),
    }
    if plan.state:
        activity["state"] = _pad(plan.state)
    if level < 3 and plan.timestamps is not None:
        timestamps = {"start": int(plan.timestamps[0])}
        if plan.timestamps[1] is not None:
            timestamps["end"] = int(plan.timestamps[1])
        activity["timestamps"] = timestamps
    if level < 2 and plan.large_image:
        assets = {"large_image": plan.large_image}
        if plan.large_text:
            assets["large_text"] = _pad(plan.large_text)
        if plan.small_image:
            assets["small_image"] = plan.small_image
            if plan.small_text:
                assets["small_text"] = _pad(plan.small_text)
        activity["assets"] = assets
    if level < 1:
        activity["status_display_type"] = STATUS_DISPLAY_DETAILS
        if plan.details_url:
            activity["details_url"] = plan.details_url
    return activity


# ========== 介面 ==========

class PresenceLinkButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"music_presence:(?P<action>link|reconnect)",
):
    """公開提示與重新連結通知上的按鈕：誰按都只會開啟「自己的」私人授權流程。"""

    def __init__(self, action: str = "link", *, label: Optional[str] = None):
        self.action = action if action in ("link", "reconnect") else "link"
        if label is None:
            label = t("music.presence.btn.reconnect") if self.action == "reconnect" else t("music.presence.btn.link")
        super().__init__(
            discord.ui.Button(
                style=discord.ButtonStyle.primary,
                label=label,
                emoji="🎧",
                custom_id=f"music_presence:{self.action}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Item, match: re.Match):
        label = getattr(item, "label", None)
        return cls(match.group("action"), label=label if isinstance(label, str) and label else None)

    async def callback(self, interaction: discord.Interaction):
        await open_consent(interaction)


class PresenceFlowView(discord.ui.LayoutView):
    """私人授權流程（ephemeral）的檢視：只接受開啟它的人操作。"""

    def __init__(self, user_id: int, *, timeout: Optional[float] = 600):
        super().__init__(timeout=timeout)
        self.user_id = user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if getattr(interaction.user, "id", None) == self.user_id:
            return True
        try:
            await interaction.response.send_message(t("music.presence.err.not_yours"), ephemeral=True)
        except discord.HTTPException:
            pass
        return False


def _fallback_mentions() -> dict[str, str]:
    return {sub: f"`/{COMMAND_GROUP} {sub}`" for sub in COMMAND_SUBS}


def build_intro_view(*, bot_name: str, commands: dict[str, str], user_ids: Iterable[int] = ()) -> discord.ui.LayoutView:
    """首次介紹：精簡卡片 + 單一「連結 Rich Presence」按鈕（互動按鈕，不是網址）。"""
    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container(accent_colour=COLOR_PRESENCE)
    lines = [f"### 🎧 {t('music.presence.intro.title')}", t("music.presence.intro.body", bot=bot_name)]
    mentions = " ".join(f"<@{user_id}>" for user_id in user_ids)
    if mentions:
        lines.append(f"-# {t('music.presence.intro.listeners', users=mentions)}")
    container.add_item(discord.ui.TextDisplay("\n".join(lines)))
    container.add_item(discord.ui.ActionRow(PresenceLinkButton("link")))
    container.add_item(discord.ui.TextDisplay(f"-# {t('music.presence.intro.footer', command=commands['link'])}"))
    view.add_item(container)
    # 按鈕是全域註冊的 DynamicItem；先 stop() 讓 view 不進 ViewStore，
    # 否則 view 被移除時會連 DynamicItem 的註冊一起拿掉（見 ai.py / MessageImage.py）
    view.stop()
    return view


def build_consent_view(manager: "PresenceManager", user_id: int, *, bot_name: str, commands: dict[str, str],
                       already_linked: bool = False) -> PresenceFlowView:
    """說明 Rich Presence 會做什麼、為什麼 Discord 要求社交權限，並要求使用者明確同意。"""
    view = PresenceFlowView(user_id, timeout=600)
    container = discord.ui.Container(accent_colour=COLOR_PRESENCE)
    header = [f"## 🎧 {t('music.presence.consent.title')}"]
    if already_linked:
        header.append(f"-# {t('music.presence.consent.already_linked')}")
    container.add_item(discord.ui.TextDisplay("\n".join(header)))
    sections = (
        (t("music.presence.consent.what_heading"), t("music.presence.consent.what", bot=bot_name)),
        (t("music.presence.consent.why_heading"), t("music.presence.consent.why", bot=bot_name)),
        (t("music.presence.consent.uses_heading", bot=bot_name), t("music.presence.consent.uses")),
        (t("music.presence.consent.never_heading", bot=bot_name), t("music.presence.consent.never")),
        (
            t("music.presence.consent.control_heading"),
            t("music.presence.consent.control", bot=bot_name, disable=commands["disable"], disconnect=commands["disconnect"]),
        ),
    )
    container.add_item(discord.ui.TextDisplay("\n\n".join(f"**{heading}**\n{body}" for heading, body in sections)))
    container.add_item(discord.ui.TextDisplay(f"-# ⚠️ {t('music.presence.consent.experimental')}"))
    authorize = discord.ui.Button(style=discord.ButtonStyle.primary, emoji="🔐", label=t("music.presence.btn.authorize"))
    cancel = discord.ui.Button(style=discord.ButtonStyle.secondary, label=t("common.btn.cancel"))

    async def on_authorize(interaction: discord.Interaction):
        await manager.begin_authorization(interaction)

    async def on_cancel(interaction: discord.Interaction):
        await manager.cancel_authorization(interaction)

    authorize.callback = on_authorize
    cancel.callback = on_cancel
    container.add_item(discord.ui.ActionRow(authorize, cancel))
    view.add_item(container)
    return view


@dataclass
class PendingAuthorization:
    user_id: int
    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: Optional[str]
    expires_at: float
    interval: float
    locale: str
    interaction: Any = None
    task: Optional[asyncio.Task] = None
    finished: bool = False


def build_device_view(manager: "PresenceManager", pending: PendingAuthorization) -> PresenceFlowView:
    """顯示這位使用者專屬的授權碼與授權網址（只出現在他自己的私人訊息裡）。"""
    remaining = max(60.0, pending.expires_at - time.time() + 60)
    view = PresenceFlowView(pending.user_id, timeout=remaining)
    container = discord.ui.Container(accent_colour=COLOR_PRESENCE)
    code = pending.user_code.replace("`", "")
    expires = t("music.presence.device.expires", time=f"<t:{int(pending.expires_at)}:R>")
    lines = [
        f"## 🔐 {t('music.presence.device.title')}",
        t("music.presence.device.steps", url=f"<{pending.verification_uri}>"),
        f"-# {t('music.presence.device.code')}",
        f"### `{code}`",
        f"-# {expires} · {t('music.presence.device.private')}",
        f"-# {t('music.presence.device.waiting')}",
    ]
    container.add_item(discord.ui.TextDisplay("\n".join(lines)))
    link = discord.ui.Button(
        style=discord.ButtonStyle.link,
        url=pending.verification_uri_complete or pending.verification_uri,
        label=t("music.presence.btn.open_discord"),
    )
    cancel = discord.ui.Button(style=discord.ButtonStyle.secondary, label=t("common.btn.cancel"))

    async def on_cancel(interaction: discord.Interaction):
        await manager.cancel_authorization(interaction)

    cancel.callback = on_cancel
    container.add_item(discord.ui.ActionRow(link, cancel))
    view.add_item(container)
    return view


def build_result_view(manager: "PresenceManager", user_id: int, outcome: str, *, bot_name: str,
                      commands: dict[str, str]) -> discord.ui.LayoutView:
    if outcome == "success":
        view = discord.ui.LayoutView(timeout=None)
        container = discord.ui.Container(accent_colour=COLOR_SUCCESS)
        lines = [
            t("music.presence.result.success", bot=bot_name),
            f"-# {t('music.presence.result.success_hint', status=commands['status'], disable=commands['disable'])}",
        ]
        container.add_item(discord.ui.TextDisplay("\n".join(lines)))
        view.add_item(container)
        return view
    retry = outcome in RETRYABLE_OUTCOMES
    view = PresenceFlowView(user_id, timeout=600) if retry else discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container(accent_colour=COLOR_WARN if outcome != "cancelled" else COLOR_PRESENCE)
    container.add_item(discord.ui.TextDisplay(t(RESULT_KEYS.get(outcome, "music.presence.result.error"))))
    if retry:
        button = discord.ui.Button(style=discord.ButtonStyle.primary, emoji="🔁", label=t("music.presence.btn.retry"))

        async def on_retry(interaction: discord.Interaction):
            await manager.begin_authorization(interaction)

        button.callback = on_retry
        container.add_item(discord.ui.ActionRow(button))
    view.add_item(container)
    return view


def build_status_view(info: dict[str, Any], *, commands: dict[str, str]) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container(accent_colour=COLOR_PRESENCE)
    lines = [f"## 🎧 {t('music.presence.status.title')}"]
    feature = info.get("feature")
    if feature == "disabled":
        lines.append(t("music.presence.status.feature_off"))
    elif feature is not None:
        lines.append(t("music.presence.status.feature_unavailable"))
    status = info.get("status")
    if status == STATUS_LINKED:
        lines.append(t("music.presence.status.linked"))
        if info.get("enabled", True):
            lines.append(t("music.presence.status.enabled"))
        else:
            lines.append(t("music.presence.status.disabled", enable=commands["enable"]))
        showing = info.get("showing")
        if showing:
            lines.append(t("music.presence.status.active", title=discord.utils.escape_markdown(showing)))
        else:
            lines.append(t("music.presence.status.idle"))
    elif status == STATUS_RECONNECT:
        lines.append(t("music.presence.status.needs_reconnect"))
    else:
        lines.append(t("music.presence.status.unlinked"))
    container.add_item(discord.ui.TextDisplay("\n".join(lines)))
    if feature is None and status != STATUS_LINKED:
        container.add_item(discord.ui.ActionRow(PresenceLinkButton("reconnect" if status == STATUS_RECONNECT else "link")))
    hint = t(
        "music.presence.status.hint",
        link=commands["link"],
        enable=commands["enable"],
        disable=commands["disable"],
        disconnect=commands["disconnect"],
    )
    container.add_item(discord.ui.TextDisplay(f"-# {hint}"))
    view.add_item(container)
    view.stop()
    return view


def build_reconnect_view(*, bot_name: str, commands: dict[str, str], user_id: Optional[int] = None) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container(accent_colour=COLOR_WARN)
    lines = [f"### 🔌 {t('music.presence.reconnect.title')}"]
    if user_id is not None:
        lines.append(f"<@{user_id}>")
    lines.append(t("music.presence.reconnect.body", bot=bot_name, disconnect=commands["disconnect"]))
    container.add_item(discord.ui.TextDisplay("\n".join(lines)))
    container.add_item(discord.ui.ActionRow(PresenceLinkButton("reconnect")))
    view.add_item(container)
    view.stop()
    return view


async def _send_ephemeral(interaction: discord.Interaction, *, content: Optional[str] = None,
                          view: Optional[discord.ui.LayoutView] = None) -> None:
    kwargs: dict[str, Any] = {"ephemeral": True}
    if view is not None:
        kwargs["view"] = view
    else:
        kwargs["content"] = content
        kwargs["allowed_mentions"] = discord.AllowedMentions.none()
    try:
        if interaction.response.is_done():
            await interaction.followup.send(**kwargs)
        else:
            await interaction.response.send_message(**kwargs)
    except discord.HTTPException as e:
        _log(f"Failed to send a Rich Presence reply: {type(e).__name__}", level=logging.WARNING)


async def _edit_original(interaction: Any, view: discord.ui.LayoutView) -> None:
    if interaction is None:
        return
    try:
        await interaction.edit_original_response(view=view)
    except (discord.HTTPException, AttributeError, TypeError) as e:
        _log(f"Could not update a Rich Presence authorization message: {type(e).__name__}", level=logging.DEBUG)


# ========== 執行期狀態 ==========

@dataclass
class _UserRuntime:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    generation: int = 0
    handle: Optional[asyncio.TimerHandle] = None
    due_at: float = 0.0
    queued: bool = False
    running: bool = False
    rerun: bool = False
    retry_at: Optional[float] = None
    not_before: float = 0.0
    failures: int = 0
    credentials: Optional[dict] = None
    credential_version: int = -1
    expires_at: float = 0.0
    session_token: Optional[str] = None
    session_loaded: bool = False
    session_active: bool = False
    sent_key: Optional[tuple] = None
    sent_timestamps: Optional[tuple] = None
    sent_guild: Optional[int] = None
    sent_at: float = 0.0
    last_request_at: float = 0.0
    payload_level: int = 0


@dataclass(frozen=True)
class DisconnectResult:
    outcome: str                 # "done" | "not_linked" | "error"
    revoked: bool = False
    kept_grant: bool = False


# ========== 管理器 ==========

class PresenceManager:
    """Rich Presence 的狀態、授權、排程與 Discord 請求。所有公開掛鉤都是同步、不會丟例外給呼叫端。"""

    def __init__(
        self,
        *,
        bot: Any,
        config: Callable[..., Any],
        snapshot_provider: Optional[Callable[[int], Optional[PlaybackSnapshot]]] = None,
        guild_ids_provider: Optional[Callable[[], Iterable[int]]] = None,
        channel_provider: Optional[Callable[[int], Any]] = None,
        db_path: Optional[str] = None,
        http: Optional[PresenceHTTP] = None,
        locale_resolver: Optional[Callable[[int], str]] = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ):
        self.bot = bot
        self._config = config
        self._snapshot_provider = snapshot_provider or (lambda guild_id: None)
        self._guild_ids_provider = guild_ids_provider or (lambda: (g.id for g in getattr(bot, "guilds", ())))
        self._playback_suspended = False
        self._channel_provider = channel_provider or (lambda guild_id: None)
        self._db_path = db_path
        self._locale_resolver = locale_resolver
        self._clock = clock
        self._wall = wall_clock
        self.http = http or PresenceHTTP(clock=clock)
        self.api = PresenceAPI(self.http, self._client_credentials)
        self.debounce = UPDATE_DEBOUNCE_SECONDS
        self.settle_delay = SETTLE_DELAY_SECONDS
        self.intro_delay = INTRO_BATCH_DELAY_SECONDS

        self._store: Optional[PresenceStore] = None
        self._records: dict[int, PresenceRecord] = {}
        self._runtime: dict[int, _UserRuntime] = {}
        self._guilds: dict[int, PlaybackSnapshot] = {}
        self._voice_home: dict[int, int] = {}
        self._settle_handles: dict[int, asyncio.TimerHandle] = {}
        self._pending_auth: dict[int, PendingAuthorization] = {}
        self._auth_locks: dict[int, asyncio.Lock] = {}
        self._auth_tasks: set[asyncio.Task] = set()
        self._intro_pending: dict[int, set[int]] = {}
        self._intro_handles: dict[int, asyncio.TimerHandle] = {}
        self._intro_cooldown: dict[int, float] = {}
        self._tasks: set[asyncio.Task] = set()
        self._workers: list[asyncio.Task] = []
        self._keepalive_task: Optional[asyncio.Task] = None
        self._queue: Optional[asyncio.Queue] = None
        self._circuits: dict[str, float] = {}
        self._payload_level = 0
        self._payload_failures: dict[int, int] = {}
        self._cipher_cache: tuple[str, Optional[CredentialCipher]] = ("", None)
        self._mentions: Optional[dict[str, str]] = None
        self._mentions_at = 0.0
        self._mentions_task: Optional[asyncio.Task] = None
        self._warned: set[str] = set()
        self._started = False
        self._closed = False

    # ---------- 設定 ----------

    def _cfg(self, key: str, default: Any = None) -> Any:
        try:
            return self._config(key, default)
        except Exception:
            return default

    def _cfg_int(self, key: str, default: int, minimum: int, maximum: int) -> int:
        value = self._cfg(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return default
        number = _safe_int(value, default)
        return max(minimum, min(maximum, number))

    @property
    def feature_enabled(self) -> bool:
        return self._cfg("music_presence_enabled", False) is True

    def _bot_application_id(self) -> Optional[int]:
        app_id = getattr(self.bot, "application_id", None)
        return app_id if isinstance(app_id, int) and not isinstance(app_id, bool) and app_id > 0 else None

    def application_id(self) -> Optional[int]:
        configured = self._cfg_int("music_presence_application_id", 0, 0, 2 ** 63 - 1)
        return configured or self._bot_application_id()

    def _client_secret(self) -> Optional[str]:
        secret = self._cfg("music_presence_client_secret", "")
        if isinstance(secret, str) and secret.strip():
            return secret.strip()
        # 只有在 Presence 用的就是 Bot 本身的 application 時，才沿用網站 OAuth 的 client_secret
        if self.application_id() is not None and self.application_id() == self._bot_application_id():
            fallback = self._cfg("client_secret", "")
            if isinstance(fallback, str) and fallback.strip():
                return fallback.strip()
        return None

    def _client_credentials(self) -> tuple[str, Optional[str]]:
        return str(self.application_id() or ""), self._client_secret()

    def _cipher(self) -> Optional[CredentialCipher]:
        raw = os.environ.get(ENCRYPTION_KEY_ENV) or self._cfg("music_presence_encryption_key", "")
        raw = raw if isinstance(raw, str) else ""
        if self._cipher_cache[0] != raw:
            key = CredentialCipher.decode_key(raw)
            cipher = None
            if key is not None and AESGCM is not None:
                try:
                    cipher = CredentialCipher(key)
                except CredentialError:
                    cipher = None
            self._cipher_cache = (raw, cipher)
        return self._cipher_cache[1]

    def _activity_type(self) -> int:
        return self._cfg_int("music_presence_activity_type", 2, 0, 5)

    def _keepalive_seconds(self) -> int:
        return self._cfg_int("music_presence_keepalive_seconds", DEFAULT_KEEPALIVE_SECONDS, MIN_KEEPALIVE_SECONDS, MAX_KEEPALIVE_SECONDS)

    def _revoke_mode(self) -> str:
        value = self._cfg("music_presence_revoke_mode", REVOKE_MODES[0])
        return value if value in REVOKE_MODES else REVOKE_MODES[0]

    def _bot_name(self) -> str:
        name = getattr(getattr(self.bot, "user", None), "name", None)
        return name if isinstance(name, str) and name else "Bot"

    def _bot_tag(self) -> str:
        """活動小圖的文字：``名稱#1234``；沒有舊式標籤（discriminator 為 0）時只顯示名稱。"""
        discriminator = getattr(getattr(self.bot, "user", None), "discriminator", None)
        if isinstance(discriminator, str) and discriminator.strip("0"):
            return f"{self._bot_name()}#{discriminator}"
        return self._bot_name()

    def _bot_avatar_url(self) -> Optional[str]:
        avatar = getattr(getattr(self.bot, "user", None), "display_avatar", None)
        if avatar is None:
            return None
        try:
            url = avatar.with_size(256).with_static_format("png").url
        except Exception:
            return None
        return url if isinstance(url, str) else None

    def _activity_name(self) -> str:
        name = self._cfg("music_presence_activity_name", "")
        if isinstance(name, str) and name.strip():
            return clip_text(name)
        return clip_text(self._bot_name())

    def _user_locale(self, user_id: int) -> str:
        try:
            if self._locale_resolver is not None:
                return self._locale_resolver(user_id)
            return i18n.resolve_locale(user_id=user_id)
        except Exception:
            return i18n.DEFAULT_LOCALE

    @staticmethod
    def _guild_locale(guild_id: Optional[int]) -> str:
        try:
            return i18n.resolve_locale(guild_id=guild_id)
        except Exception:
            return i18n.DEFAULT_LOCALE

    def _warn_once(self, key: str, message: str, *, level: int = logging.WARNING) -> None:
        if key in self._warned:
            return
        self._warned.add(key)
        _log(message, level=level)

    # ---------- 可用性與生命週期 ----------

    def unavailable_reason(self) -> Optional[str]:
        if self._closed:
            return "shutdown"
        if not self.feature_enabled:
            return "disabled"
        if AESGCM is None:
            return "crypto_missing"
        if self._cipher() is None:
            return "key_missing"
        if self.application_id() is None:
            return "app_missing"
        return None

    def ready(self) -> bool:
        """掛鉤與 keepalive 共用同一個停用、恢復入口，避免重新發佈已過時的播放狀態。"""
        if self._closed:
            return False
        if not self.feature_enabled:
            self._suspend_playback()
            return False
        if not self._started:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return False
            if not self.start():
                return False
        if self.unavailable_reason() is not None:
            return False
        if self._playback_suspended:
            self._resume_playback()
        return True

    def _suspend_playback(self) -> None:
        if self._playback_suspended:
            return
        self._playback_suspended = True
        self._guilds.clear()
        self._voice_home.clear()
        for handles in (self._settle_handles, self._intro_handles):
            for handle in handles.values():
                handle.cancel()
            handles.clear()
        self._intro_pending.clear()
        for user_id, st in list(self._runtime.items()):
            if st.session_active or st.running:
                self._touch(user_id, 0)

    def _resume_playback(self) -> None:
        # Events during suspension were intentionally ignored. Re-read only
        # current sessions, including guilds that started playing while disabled.
        listeners = set()
        for guild_id in self._guild_ids_provider():
            try:
                snapshot = self._snapshot_provider(guild_id)
            except Exception as error:
                _log(f"Rich Presence snapshot failed: {type(error).__name__}", level=logging.WARNING)
                continue
            if snapshot is not None:
                self._store_snapshot(guild_id, snapshot)
                for user_id in snapshot.listeners:
                    if self._tracked(user_id):
                        self._voice_home[user_id] = guild_id
                        listeners.add(user_id)
        self._playback_suspended = False
        for user_id in listeners:
            self._touch(user_id, 0)

    def _resolve_db_path(self) -> str:
        if self._db_path:
            return self._db_path
        from database import db
        return db.db_path

    def _ensure_store(self) -> bool:
        if self._store is not None:
            return True
        try:
            store = PresenceStore(self._resolve_db_path())
            store.init()
            self._records = store.load_index()
            self._store = store
            return True
        except Exception as e:
            self._warn_once("store", f"Rich Presence storage is unavailable: {type(e).__name__}", level=logging.ERROR)
            return False

    def start(self) -> bool:
        """啟動 worker 與 keepalive。只讀取不含憑證的索引，啟動時不會大量 refresh 權杖。"""
        if self._started or self._closed:
            return self._started
        reason = self.unavailable_reason()
        if reason is not None:
            if reason == "disabled":
                self._suspend_playback()
            else:
                self._warn_once(f"start:{reason}", f"Music Rich Presence is enabled but unavailable: {reason}")
            return False
        if not self._ensure_store():
            return False
        workers = self._cfg_int("music_presence_max_concurrency", DEFAULT_MAX_CONCURRENCY, 1, MAX_CONCURRENCY_LIMIT)
        self.http.set_max_concurrency(workers)
        self._queue = asyncio.Queue()
        self._workers = [asyncio.create_task(self._worker()) for _ in range(workers)]
        self._keepalive_task = asyncio.create_task(self._keepalive_loop())
        self._started = True
        _log("Music Rich Presence started (experimental headless sessions)")
        return True

    @property
    def started(self) -> bool:
        return self._started and not self._closed

    def _spawn(self, coro, *, bucket: Optional[set] = None) -> Optional[asyncio.Task]:
        if self._closed:
            coro.close()
            return None
        task = asyncio.create_task(coro)
        target = self._tasks if bucket is None else bucket
        target.add(task)
        task.add_done_callback(target.discard)
        return task

    # ---------- Music.py 掛鉤（同步） ----------

    def note_voice_state(self, user_id: int, guild_id: int, connected: bool) -> None:
        """任何伺服器的語音狀態變化。同一帳號同時只能在一個語音頻道，最後加入的伺服器才算數。"""
        if not self.ready() or not self._tracked(user_id):
            return
        if connected:
            self._voice_home[user_id] = guild_id
        elif self._voice_home.get(user_id) == guild_id:
            self._voice_home.pop(user_id, None)
        self._touch(user_id)

    def update_guild(self, guild_id: int, snapshot: Optional[PlaybackSnapshot], *, settle: bool = False) -> None:
        if not self.ready():
            return
        previous = self._store_snapshot(guild_id, snapshot)
        affected = set(previous.listeners) if previous is not None else set()
        if snapshot is not None:
            affected |= set(snapshot.listeners)
        affected |= {user_id for user_id, st in self._runtime.items() if st.sent_guild == guild_id}
        for user_id in affected:
            if self._tracked(user_id):
                self._touch(user_id)
        if snapshot is not None and settle and snapshot.state == STATE_PLAYING:
            self._schedule_settle(guild_id)
        elif snapshot is None:
            handle = self._settle_handles.pop(guild_id, None)
            if handle is not None:
                handle.cancel()

    def clear_guild(self, guild_id: int) -> None:
        self.update_guild(guild_id, None)

    def guild_snapshot(self, guild_id: int) -> Optional[PlaybackSnapshot]:
        return self._guilds.get(guild_id)

    def _store_snapshot(self, guild_id: int, snapshot: Optional[PlaybackSnapshot]) -> Optional[PlaybackSnapshot]:
        previous = self._guilds.get(guild_id)
        if snapshot is None:
            self._guilds.pop(guild_id, None)
        else:
            self._guilds[guild_id] = snapshot
        return previous

    def offer_intro(self, guild_id: int, user_ids: Optional[Iterable[int]] = None) -> None:
        """有人開始收聽：把還沒看過介紹的人放進這個伺服器的批次，稍後在音樂頻道發一則精簡提示。"""
        if not self.ready():
            return
        if user_ids is None:
            snapshot = self._guilds.get(guild_id)
            if snapshot is None or not snapshot.active:
                return
            user_ids = snapshot.listeners
        fresh = {user_id for user_id in user_ids if isinstance(user_id, int) and self._needs_intro(user_id)}
        if not fresh:
            return
        self._intro_pending.setdefault(guild_id, set()).update(fresh)
        if guild_id not in self._intro_handles:
            loop = asyncio.get_running_loop()
            self._intro_handles[guild_id] = loop.call_later(self.intro_delay, self._spawn_intro_flush, guild_id)

    async def offer_intro_ephemeral(self, interaction: discord.Interaction) -> bool:
        """斜線指令開始收聽時，直接用私人訊息給這位使用者介紹，不在頻道裡洗版。"""
        if not self.ready():
            return False
        guild = getattr(interaction, "guild", None)
        user_id = getattr(getattr(interaction, "user", None), "id", None)
        if guild is None or not isinstance(user_id, int) or not self._needs_intro(user_id):
            return False
        snapshot = self._guilds.get(guild.id)
        if snapshot is None or not snapshot.active or user_id not in snapshot.listeners:
            return False
        if not self._claim_intro([user_id]):
            return False
        try:
            view = build_intro_view(bot_name=self._bot_name(), commands=self.command_mentions())
            await interaction.followup.send(view=view, ephemeral=True)
            return True
        except Exception as e:
            self._release_intro([user_id])
            _log(f"Could not send the Rich Presence introduction privately: {type(e).__name__}", level=logging.DEBUG)
            return False

    # ---------- 排程 ----------

    def _rt(self, user_id: int) -> _UserRuntime:
        st = self._runtime.get(user_id)
        if st is None:
            st = _UserRuntime()
            self._runtime[user_id] = st
        return st

    def _tracked(self, user_id: int) -> bool:
        record = self._records.get(user_id)
        if record is not None and record.status == STATUS_LINKED:
            return True
        st = self._runtime.get(user_id)
        return st is not None and st.session_active

    def _touch(self, user_id: int, delay: Optional[float] = None) -> None:
        """期望狀態可能變了：版本 +1 並排程重新比對（debounce 合併同一波事件）。"""
        st = self._rt(user_id)
        st.generation += 1
        self._schedule(user_id, self.debounce if delay is None else delay)

    def _schedule(self, user_id: int, delay: float) -> None:
        if self._closed or self._queue is None:
            return
        st = self._rt(user_id)
        if st.running:
            st.rerun = True
            return
        if st.queued:
            return
        delay = max(0.0, delay)
        due = self._clock() + delay
        if st.handle is not None:
            # 已經排程：只會提前，不會延後，持續湧入的事件不會讓更新永遠發不出去
            if st.due_at <= due:
                return
            st.handle.cancel()
        st.due_at = due
        st.handle = asyncio.get_running_loop().call_later(delay, self._enqueue, user_id)

    def _enqueue(self, user_id: int) -> None:
        st = self._runtime.get(user_id)
        if st is None or self._closed or self._queue is None:
            return
        st.handle = None
        if st.running:
            st.rerun = True
            return
        if st.queued:
            return
        st.queued = True
        self._queue.put_nowait(user_id)

    def _defer(self, st: _UserRuntime, delay: float) -> None:
        """只能在 worker 內呼叫：處理完後在 delay 秒後再試一次。"""
        retry_at = self._clock() + max(0.0, delay)
        st.retry_at = retry_at if st.retry_at is None else max(st.retry_at, retry_at)

    async def _worker(self) -> None:
        queue = self._queue
        while True:
            user_id = await queue.get()
            st = self._runtime.get(user_id)
            try:
                if st is None:
                    continue
                st.queued = False
                st.running = True
                try:
                    async with st.lock:
                        await self._reconcile(user_id, st)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    _log(f"Rich Presence update failed unexpectedly: {type(e).__name__}", level=logging.WARNING)
                    st.not_before = max(st.not_before, self._clock() + BACKOFF_BASE_SECONDS)
                    self._defer(st, BACKOFF_BASE_SECONDS)
                finally:
                    st.running = False
                    delays = []
                    if st.rerun:
                        delays.append(self.debounce)
                    if st.retry_at is not None:
                        delays.append(st.retry_at - self._clock())
                    st.rerun = False
                    st.retry_at = None
                    if delays and not self._closed:
                        self._schedule(user_id, max(delays))
            finally:
                queue.task_done()

    # ---------- 比對與送出 ----------

    def _attributed_snapshot(self, user_id: int) -> Optional[PlaybackSnapshot]:
        home = self._voice_home.get(user_id)
        if home is not None:
            snapshot = self._guilds.get(home)
            return snapshot if snapshot is not None and user_id in snapshot.listeners else None
        best = None
        for snapshot in self._guilds.values():
            if user_id in snapshot.listeners and (best is None or snapshot.captured_at > best.captured_at):
                best = snapshot
        return best

    def _desired(self, user_id: int) -> Optional[ActivityPlan]:
        if not self.feature_enabled:
            return None
        record = self._records.get(user_id)
        if record is None or record.status != STATUS_LINKED or not record.enabled:
            return None
        snapshot = self._attributed_snapshot(user_id)
        if snapshot is None or not snapshot.active:
            return None
        return plan_activity(
            snapshot,
            locale=self._user_locale(user_id),
            bot_image=self._bot_avatar_url(),
            bot_text=self._bot_tag(),
        )

    def _up_to_date(self, st: _UserRuntime, plan: ActivityPlan, now: float) -> bool:
        return (
            st.session_active
            and st.sent_key == plan.key
            and now - st.sent_at < self._keepalive_seconds()
            and timestamps_close(st.sent_timestamps, plan.timestamps)
        )

    def _circuit_remaining(self, name: str) -> float:
        return max(0.0, self._circuits.get(name, 0.0) - self._clock())

    def _open_circuit(self, name: str, seconds: float, message: str) -> None:
        until = self._clock() + seconds
        if self._circuits.get(name, 0.0) < until:
            self._circuits[name] = until
        _log(message, level=logging.ERROR)

    async def _reconcile(self, user_id: int, st: _UserRuntime) -> None:
        """在送出前的最後一刻重新計算期望狀態；過時的事件不會蓋掉較新的狀態。"""
        for _ in range(3):
            if self._closed:
                return
            generation = st.generation
            now = self._clock()
            if now < st.not_before:
                self._defer(st, st.not_before - now)
                return
            self._load_session_token(user_id, st)
            plan = self._desired(user_id)
            if plan is None:
                if st.session_active:
                    blocked = self._circuit_remaining("activity")
                    if blocked > 0:
                        self._defer(st, blocked)
                        return
                    await self._end_session(user_id, st)
                else:
                    st.sent_key = None
            elif not self._up_to_date(st, plan, now):
                blocked = self._circuit_remaining("activity")
                if blocked > 0:
                    self._defer(st, blocked)
                    return
                wait = st.last_request_at + MIN_UPDATE_INTERVAL_SECONDS - now if st.last_request_at else 0.0
                if wait > 0:
                    self._defer(st, wait)
                    return
                await self._push(user_id, st, plan)
            if st.generation == generation or st.retry_at is not None:
                return

    async def _push(self, user_id: int, st: _UserRuntime, plan: ActivityPlan) -> None:
        credentials = await self._credentials(user_id, st)
        if credentials is None:
            return
        level = max(self._payload_level, st.payload_level)
        refreshed = False
        token_dropped = False
        application_id = self.application_id()
        name = self._activity_name()
        activity_type = self._activity_type()
        for _ in range(MAX_PUSH_ATTEMPTS):
            activity = render_activity(plan, level=level, application_id=application_id, name=name, activity_type=activity_type)
            st.last_request_at = self._clock()
            result = await self.api.update_session(credentials["access_token"], activity, st.session_token)
            if result.ok:
                self._push_succeeded(user_id, st, plan, result, level)
                return
            if result.status == 401 and not refreshed:
                refreshed = True
                credentials = await self._credentials(user_id, st, force_refresh=True)
                if credentials is None:
                    return
                continue
            if result.status == 429:
                self._rate_limited(st, result)
                return
            if result.temporary:
                self._backoff(st, result, "update")
                return
            if result.status == 403:
                await self._forbidden(user_id, st, credentials)
                return
            if result.status in (400, 404) and st.session_token and not token_dropped and bad_request_kind(result) != "payload":
                # 多半是 session 已經過期：改成建立新的 session（不是授權問題）
                token_dropped = True
                self._forget_session(user_id, st)
                continue
            if result.status == 404:
                self._open_circuit(
                    "activity",
                    ENDPOINT_GONE_SECONDS,
                    f"The headless session endpoint is unavailable ({result.describe()}); pausing Rich Presence updates",
                )
                self._defer(st, ENDPOINT_GONE_SECONDS)
                return
            if result.status == 400 and level < MAX_PAYLOAD_LEVEL:
                self._note_payload_failure(level, result)
                level += 1
                st.payload_level = level
                continue
            if result.status == 400:
                self._open_circuit(
                    "activity",
                    CIRCUIT_SECONDS,
                    f"Discord rejected even the minimal Rich Presence payload ({result.describe()}); "
                    "check music_presence_activity_type",
                )
                self._defer(st, CIRCUIT_SECONDS)
                return
            self._backoff(st, result, "update")
            return
        self._backoff(st, None, "update")

    def _push_succeeded(self, user_id: int, st: _UserRuntime, plan: ActivityPlan, result: APIResult, level: int) -> None:
        data = result.data if isinstance(result.data, dict) else {}
        token = data.get("token")
        if isinstance(token, str) and token and token != st.session_token:
            st.session_token = token
            self._persist_session_token(user_id, token)
        st.session_active = True
        st.sent_key = plan.key
        st.sent_timestamps = plan.timestamps
        st.sent_guild = plan.guild_id
        st.sent_at = self._clock()
        st.failures = 0
        st.payload_level = level

    def _note_payload_failure(self, level: int, result: APIResult) -> None:
        count = self._payload_failures.get(level, 0) + 1
        self._payload_failures[level] = count
        if count >= PAYLOAD_LEVEL_GLOBAL_AFTER and self._payload_level <= level:
            self._payload_level = level + 1
            _log(
                f"Discord keeps rejecting Rich Presence payload level {level} ({result.describe()}); "
                "using a simpler payload from now on",
                level=logging.WARNING,
            )

    async def _end_session(self, user_id: int, st: _UserRuntime) -> None:
        credentials = await self._credentials(user_id, st)
        if credentials is None:
            record = self._records.get(user_id)
            if record is None or record.status != STATUS_LINKED or st.retry_at is None:
                # 驗證不了身分就刪不掉；Headless Session 會在 20 分鐘內自動過期
                self._forget_session(user_id, st)
            return
        for attempt in range(2):
            st.last_request_at = self._clock()
            result = await self.api.delete_session(credentials["access_token"], st.session_token)
            if result.ok or result.status == 404:
                self._forget_session(user_id, st)
                return
            if result.status == 401 and attempt == 0:
                credentials = await self._credentials(user_id, st, force_refresh=True)
                if credentials is None:
                    return
                continue
            if result.status == 429:
                self._rate_limited(st, result)
                return
            if result.temporary:
                self._backoff(st, result, "delete")
                return
            _log(f"Could not delete a headless session ({result.describe()}); it will expire on its own", level=logging.WARNING)
            self._forget_session(user_id, st)
            return

    def _forget_session(self, user_id: int, st: _UserRuntime, *, persist: bool = True) -> None:
        had_token = st.session_token is not None
        st.session_active = False
        st.session_token = None
        st.sent_key = None
        st.sent_timestamps = None
        st.sent_guild = None
        if persist and had_token:
            self._persist_session_token(user_id, None)

    def _persist_session_token(self, user_id: int, token: Optional[str]) -> None:
        if self._store is None:
            return
        cipher = self._cipher()
        try:
            blob = cipher.encrypt({"token": token}, user_id=user_id, purpose="session") if token and cipher else None
            self._store.save_session_token(user_id, blob, self._wall())
        except Exception as e:
            _log(f"Failed to persist a headless session token: {type(e).__name__}", level=logging.WARNING)

    def _load_session_token(self, user_id: int, st: _UserRuntime) -> None:
        """重啟後沿用上次的 session token（更新而不是另開一個），避免同時出現兩個活動。"""
        if st.session_loaded or self._store is None:
            return
        st.session_loaded = True
        record = self._records.get(user_id)
        cipher = self._cipher()
        if record is None or record.status != STATUS_LINKED or cipher is None or st.session_token is not None:
            return
        try:
            blob = self._store.load_session_token(user_id)
            if blob is None:
                return
            token = cipher.decrypt(blob, user_id=user_id, purpose="session").get("token")
        except (CredentialError, sqlite3.Error):
            return
        if isinstance(token, str) and token:
            st.session_token = token
            st.session_active = True

    # ---------- 憑證 ----------

    async def _credentials(self, user_id: int, st: _UserRuntime, *, force_refresh: bool = False,
                           notify: bool = True) -> Optional[dict]:
        record = self._records.get(user_id)
        if record is None or record.status != STATUS_LINKED or self._store is None:
            return None
        cipher = self._cipher()
        if cipher is None:
            return None
        if st.credentials is None or st.credential_version != record.credential_version:
            try:
                row = self._store.load_credentials(user_id)
            except sqlite3.Error as e:
                _log(f"Could not read Rich Presence credentials: {type(e).__name__}", level=logging.WARNING)
                self._backoff(st, None, "storage")
                return None
            if row is None or row["status"] != STATUS_LINKED or row["credentials"] is None:
                record.status = row["status"] if row is not None and row["status"] else STATUS_UNLINKED
                return None
            try:
                data = cipher.decrypt(row["credentials"], user_id=user_id, purpose="credentials")
            except CredentialError:
                self._require_reconnect(user_id, st, "undecryptable", expected_version=row["version"], notify=notify)
                return None
            if not isinstance(data.get("access_token"), str) or not isinstance(data.get("refresh_token"), str):
                self._require_reconnect(user_id, st, "corrupt", expected_version=row["version"], notify=notify)
                return None
            st.credentials = data
            st.credential_version = row["version"]
            st.expires_at = _safe_float(row["expires_at"], 0.0)
            record.credential_version = row["version"]
        if force_refresh or st.expires_at - self._wall() < TOKEN_REFRESH_MARGIN_SECONDS:
            return await self._refresh(user_id, st, notify=notify)
        return st.credentials

    async def _refresh(self, user_id: int, st: _UserRuntime, *, notify: bool) -> Optional[dict]:
        blocked = self._circuit_remaining("oauth")
        if blocked > 0:
            self._defer(st, blocked)
            return None
        refresh_token = (st.credentials or {}).get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            self._require_reconnect(user_id, st, "missing_refresh_token", notify=notify)
            return None
        result = await self.api.refresh(refresh_token)
        data = result.data if isinstance(result.data, dict) else {}
        if result.ok and isinstance(data.get("access_token"), str) and data.get("access_token"):
            granted = scope_set(data.get("scope"))
            if not has_required_scopes(granted):
                self._require_reconnect(user_id, st, "scope_missing", notify=notify)
                return None
            rotated = data.get("refresh_token")
            credentials = {
                "access_token": data["access_token"],
                "refresh_token": rotated if isinstance(rotated, str) and rotated else refresh_token,
                "token_type": str(data.get("token_type") or "Bearer"),
            }
            expires_at = self._wall() + max(60, _safe_int(data.get("expires_in"), DEFAULT_TOKEN_LIFETIME_SECONDS))
            cipher = self._cipher()
            if cipher is None or self._store is None:
                return None
            try:
                version = self._store.rotate_credentials(
                    user_id,
                    expected_version=st.credential_version,
                    credentials=cipher.encrypt(credentials, user_id=user_id, purpose="credentials"),
                    scopes=" ".join(sorted(granted)),
                    expires_at=expires_at,
                    now=self._wall(),
                )
            except sqlite3.Error as e:
                # Discord 已經換掉舊的 refresh token；寫不進資料庫時只能先留在記憶體繼續用
                _log(f"Failed to persist rotated Rich Presence credentials: {type(e).__name__}", level=logging.ERROR)
                st.credentials = credentials
                st.expires_at = expires_at
                return credentials
            if version is None:
                # 期間被解除或重新連結：這組權杖作廢，下次重新讀取
                st.credentials = None
                try:
                    fresh = self._store.load_record(user_id)
                except sqlite3.Error:
                    fresh = None
                if fresh is not None:
                    self._records[user_id] = fresh
                return None
            st.credentials = credentials
            st.credential_version = version
            st.expires_at = expires_at
            record = self._records.get(user_id)
            if record is not None:
                record.credential_version = version
            return credentials
        if result.status == 400 and result.oauth_error in PERMANENT_REFRESH_ERRORS:
            self._require_reconnect(user_id, st, f"refresh_{result.oauth_error}", notify=notify)
            return None
        if result.status == 401 or result.oauth_error in CLIENT_AUTH_ERRORS:
            # 這是 Bot 端的設定問題（client secret），不是使用者撤銷授權
            self._open_circuit(
                "oauth",
                CIRCUIT_SECONDS,
                f"OAuth2 client authentication failed while refreshing ({result.describe()}); "
                "check music_presence_client_secret",
            )
            self._defer(st, CIRCUIT_SECONDS)
            return None
        if result.status == 429:
            self._rate_limited(st, result)
            return None
        self._backoff(st, result, "token refresh")
        return None

    def _require_reconnect(self, user_id: int, st: _UserRuntime, reason: str, *,
                           expected_version: Optional[int] = None, notify: bool = True) -> None:
        """授權永久失效：停止重試，並（只一次）通知使用者重新連結。"""
        version = st.credential_version if expected_version is None else expected_version
        changed = False
        if self._store is not None:
            try:
                changed = self._store.mark_needs_reconnect(user_id, expected_version=version, reason=reason, now=self._wall())
            except sqlite3.Error as e:
                _log(f"Could not record a Rich Presence reconnect state: {type(e).__name__}", level=logging.WARNING)
        record = self._records.get(user_id)
        if record is not None and changed:
            record.status = STATUS_RECONNECT
        guild_id = st.sent_guild
        st.credentials = None
        self._forget_session(user_id, st, persist=False)
        if not changed:
            return
        _log(f"Rich Presence authorization for user {user_id} must be renewed ({reason})", level=logging.WARNING)
        if not notify or self._store is None:
            return
        try:
            claimed = self._store.claim_reconnect_notice(user_id, self._wall())
        except sqlite3.Error:
            claimed = False
        if claimed:
            if guild_id is None:
                snapshot = self._attributed_snapshot(user_id)
                guild_id = snapshot.guild_id if snapshot is not None else None
            self._spawn(self._send_reconnect_notice(user_id, guild_id))

    async def _forbidden(self, user_id: int, st: _UserRuntime, credentials: dict) -> None:
        """403：先確認授權本身是否還有效；有效的話是端點被限制，不能怪到使用者頭上。"""
        result = await self.api.oauth_me(credentials["access_token"])
        info = result.data if isinstance(result.data, dict) else {}
        if result.ok:
            application = info.get("application") if isinstance(info.get("application"), dict) else {}
            if has_required_scopes(scope_set(info.get("scopes"))) and str(application.get("id") or "") == str(self.application_id()):
                self._open_circuit(
                    "activity",
                    CIRCUIT_SECONDS,
                    "The headless session endpoint returned 403 for a valid authorization; "
                    "Discord may have restricted it. Pausing Rich Presence updates",
                )
                self._defer(st, CIRCUIT_SECONDS)
                return
            self._require_reconnect(user_id, st, "scope_missing")
            return
        if result.status == 401:
            refreshed = await self._credentials(user_id, st, force_refresh=True)
            if refreshed is not None:
                self._defer(st, MIN_UPDATE_INTERVAL_SECONDS)
            return
        if result.status == 429:
            self._rate_limited(st, result)
            return
        self._backoff(st, result, "authorization check")

    def _rate_limited(self, st: _UserRuntime, result: APIResult) -> None:
        delay = max(1.0, _safe_float(result.retry_after, 1.0))
        st.not_before = max(st.not_before, self._clock() + delay)
        self._defer(st, delay)

    def _backoff(self, st: _UserRuntime, result: Optional[APIResult], what: str) -> None:
        """暫時性失敗（網路、5xx）：指數退避，不會把授權判定為失效。"""
        st.failures += 1
        delay = min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * (2 ** min(st.failures - 1, 6)))
        st.not_before = max(st.not_before, self._clock() + delay)
        self._defer(st, delay)
        if st.failures == 1:
            detail = result.describe() if result is not None else "unknown error"
            _log(f"Rich Presence {what} failed temporarily ({detail}); retrying in {int(delay)}s", level=logging.WARNING)

    # ---------- 校正與 keepalive ----------

    def _schedule_settle(self, guild_id: int) -> None:
        handle = self._settle_handles.pop(guild_id, None)
        if handle is not None:
            handle.cancel()
        self._settle_handles[guild_id] = asyncio.get_running_loop().call_later(self.settle_delay, self._settle, guild_id)

    def _settle(self, guild_id: int) -> None:
        self._settle_handles.pop(guild_id, None)
        if not self.ready() or guild_id not in self._guilds:
            return
        try:
            snapshot = self._snapshot_provider(guild_id)
        except Exception as e:
            _log(f"Rich Presence snapshot failed: {type(e).__name__}", level=logging.WARNING)
            return
        self.update_guild(guild_id, snapshot)

    async def _keepalive_loop(self) -> None:
        while not self._closed:
            try:
                await asyncio.sleep(KEEPALIVE_TICK_SECONDS)
                self._keepalive_tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                _log(f"Rich Presence keepalive failed: {type(e).__name__}", level=logging.WARNING)

    def _keepalive_tick(self) -> None:
        if self._closed:
            return
        if not self.ready():
            # 功能在執行中被關閉：清掉還在顯示的活動，之後不再更新
            for user_id, st in list(self._runtime.items()):
                if st.session_active:
                    self._touch(user_id, 0)
            return
        now = self._clock()
        interval = self._keepalive_seconds()
        due = []
        guilds = set()
        for user_id, st in list(self._runtime.items()):
            if st.session_active and now - st.sent_at >= interval:
                due.append(user_id)
                if st.sent_guild is not None:
                    guilds.add(st.sent_guild)
        for guild_id in guilds:
            if guild_id not in self._guilds:
                continue
            try:
                snapshot = self._snapshot_provider(guild_id)
            except Exception:
                continue
            self._store_snapshot(guild_id, snapshot)
        for user_id in due:
            self._touch(user_id, 0)
        self._prune_runtime(now)

    def _prune_runtime(self, now: float) -> None:
        for user_id, st in list(self._runtime.items()):
            if (
                not st.session_active
                and not st.queued
                and not st.running
                and st.handle is None
                and not st.lock.locked()
                and now - st.last_request_at > RUNTIME_PRUNE_AFTER_SECONDS
                and now >= st.not_before
            ):
                del self._runtime[user_id]

    # ---------- 首次介紹 ----------

    def _needs_intro(self, user_id: int) -> bool:
        record = self._records.get(user_id)
        return record is None or (not record.intro_shown and record.status == STATUS_UNLINKED)

    def _claim_intro(self, user_ids: Iterable[int]) -> list[int]:
        if self._store is None:
            return []
        try:
            claimed = self._store.claim_intro(list(user_ids), self._wall())
        except sqlite3.Error as e:
            _log(f"Could not record the Rich Presence introduction: {type(e).__name__}", level=logging.WARNING)
            return []
        for user_id in claimed:
            record = self._records.get(user_id)
            if record is None:
                record = PresenceRecord(user_id)
                self._records[user_id] = record
            record.intro_shown = True
        return claimed

    def _release_intro(self, user_ids: Iterable[int]) -> None:
        user_ids = list(user_ids)
        if self._store is None or not user_ids:
            return
        try:
            self._store.release_intro(user_ids, self._wall())
        except sqlite3.Error:
            return
        for user_id in user_ids:
            record = self._records.get(user_id)
            if record is not None and record.status == STATUS_UNLINKED:
                record.intro_shown = False

    def _spawn_intro_flush(self, guild_id: int) -> None:
        self._intro_handles.pop(guild_id, None)
        self._spawn(self._flush_intro(guild_id))

    async def _flush_intro(self, guild_id: int) -> None:
        if not self.ready():
            self._intro_pending.pop(guild_id, None)
            return
        now = self._clock()
        cooldown = self._intro_cooldown.get(guild_id, 0.0) - now
        if cooldown > 0:
            # 同一個伺服器剛發過：等冷卻結束再一起發，加入的人不會各自觸發一則訊息
            if guild_id not in self._intro_handles:
                self._intro_handles[guild_id] = asyncio.get_running_loop().call_later(cooldown, self._spawn_intro_flush, guild_id)
            return
        candidates = self._intro_pending.pop(guild_id, set())
        snapshot = self._guilds.get(guild_id)
        if snapshot is None or not snapshot.active:
            return
        users = sorted(user_id for user_id in candidates if user_id in snapshot.listeners and self._needs_intro(user_id))
        if not users:
            return
        channel = self._channel_provider(guild_id)
        if channel is None:
            return
        claimed = self._claim_intro(users)
        if not claimed:
            return
        self._intro_cooldown[guild_id] = now + INTRO_GUILD_COOLDOWN_SECONDS
        try:
            with i18n.use_locale(self._guild_locale(guild_id)):
                view = build_intro_view(bot_name=self._bot_name(), commands=self.command_mentions(), user_ids=claimed)
            await channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
        except Exception as e:
            # 沒送出去就不算看過，之後換個時機再給
            self._release_intro(claimed)
            _log(f"Could not post the Rich Presence introduction: {type(e).__name__}", level=logging.WARNING)

    # ---------- 重新連結通知 ----------

    async def _send_reconnect_notice(self, user_id: int, guild_id: Optional[int]) -> None:
        """優先私訊；私訊關閉時才在使用者所在的音樂頻道提及他一次。"""
        bot_name = self._bot_name()
        commands = self.command_mentions()
        with i18n.use_locale(self._user_locale(user_id)):
            view = build_reconnect_view(bot_name=bot_name, commands=commands)
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            await user.send(view=view, allowed_mentions=discord.AllowedMentions.none())
            return
        except Exception:
            pass
        channel = self._channel_provider(guild_id) if guild_id is not None else None
        if channel is None:
            _log(f"Could not deliver the Rich Presence reconnect notice to user {user_id}", level=logging.WARNING)
            return
        with i18n.use_locale(self._guild_locale(guild_id)):
            view = build_reconnect_view(bot_name=bot_name, commands=commands, user_id=user_id)
        try:
            await channel.send(
                view=view,
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[discord.Object(id=user_id)]),
            )
        except Exception as e:
            _log(f"Could not post the Rich Presence reconnect notice: {type(e).__name__}", level=logging.WARNING)

    # ---------- 指令提及 ----------

    def command_mentions(self) -> dict[str, str]:
        """可點擊的指令提及；第一次需要時在背景查詢，先回傳純文字版本，不拖慢互動回應。"""
        if self._mentions is not None and time.monotonic() - self._mentions_at < MENTION_CACHE_SECONDS:
            return self._mentions
        if self._mentions_task is None or self._mentions_task.done():
            try:
                self._mentions_task = self._spawn(self._load_mentions())
            except RuntimeError:
                self._mentions_task = None
        return self._mentions or _fallback_mentions()

    async def _load_mentions(self) -> None:
        mentions = _fallback_mentions()
        globalenv = sys.modules.get("globalenv")
        getter = getattr(globalenv, "get_command_mention", None) if globalenv is not None else None
        if callable(getter):
            for sub in COMMAND_SUBS:
                try:
                    mention = await getter(COMMAND_GROUP, sub)
                except Exception:
                    break
                if isinstance(mention, str) and mention:
                    mentions[sub] = mention
        self._mentions = mentions
        self._mentions_at = time.monotonic()

    # ---------- 授權流程 ----------

    def _unavailable_text(self) -> str:
        return t("music.presence.err.disabled") if not self.feature_enabled else t("music.presence.err.unavailable")

    async def open_consent(self, interaction: discord.Interaction) -> None:
        """按下公開按鈕或 /music-presence link：以私人訊息說明並請使用者明確同意，不會自動開始授權。"""
        user_id = interaction.user.id
        if not self.ready():
            await _send_ephemeral(interaction, content=self._unavailable_text())
            return
        record = self._records.get(user_id)
        view = build_consent_view(
            self,
            user_id,
            bot_name=self._bot_name(),
            commands=self.command_mentions(),
            already_linked=bool(record is not None and record.status == STATUS_LINKED),
        )
        await _send_ephemeral(interaction, view=view)

    async def begin_authorization(self, interaction: discord.Interaction) -> None:
        """使用者確認後才向 Discord 要一組「這個人專屬」的 device code；重複點擊沿用同一組。"""
        user_id = interaction.user.id
        locale = i18n.current_locale()
        try:
            await interaction.response.defer()
        except discord.HTTPException:
            pass
        if not self.ready():
            await self._show_outcome(interaction, user_id, "unavailable", locale)
            return
        lock = self._auth_locks.setdefault(user_id, asyncio.Lock())
        async with lock:
            pending = self._pending_auth.get(user_id)
            if pending is not None and not pending.finished and pending.expires_at - self._wall() > 10:
                pending.interaction = interaction
                pending.locale = locale
            else:
                if len(self._pending_auth) >= MAX_PENDING_AUTHORIZATIONS:
                    await self._show_outcome(interaction, user_id, "busy", locale)
                    return
                pending = await self._create_authorization(user_id, interaction, locale)
                if pending is None:
                    await self._show_outcome(interaction, user_id, "start_failed", locale)
                    return
        await self._show_pending(pending)

    async def _create_authorization(self, user_id: int, interaction: Any, locale: str) -> Optional[PendingAuthorization]:
        result = await self.api.device_authorize(" ".join(REQUIRED_SCOPES))
        data = result.data if isinstance(result.data, dict) else {}
        device_code = data.get("device_code")
        user_code = data.get("user_code")
        uri = presence_url(data.get("verification_uri"), LINK_BUTTON_URL_LIMIT)
        if not result.ok or not isinstance(device_code, str) or not device_code or not isinstance(user_code, str) or not user_code or uri is None:
            _log(f"Could not start a Rich Presence device authorization ({result.describe()})", level=logging.WARNING)
            return None
        expires_in = max(30, min(DEVICE_FLOW_MAX_SECONDS, _safe_int(data.get("expires_in"), DEVICE_FLOW_DEFAULT_SECONDS)))
        interval = max(DEVICE_MIN_INTERVAL_SECONDS, min(60.0, _safe_float(data.get("interval"), DEVICE_DEFAULT_INTERVAL_SECONDS)))
        pending = PendingAuthorization(
            user_id=user_id,
            device_code=device_code,
            user_code=user_code,
            verification_uri=uri,
            verification_uri_complete=presence_url(data.get("verification_uri_complete"), LINK_BUTTON_URL_LIMIT),
            expires_at=self._wall() + expires_in,
            interval=interval,
            locale=locale,
            interaction=interaction,
        )
        self._pending_auth[user_id] = pending
        pending.task = self._spawn(self._poll_authorization(pending), bucket=self._auth_tasks)
        return pending

    async def _show_pending(self, pending: PendingAuthorization) -> None:
        with i18n.use_locale(pending.locale):
            view = build_device_view(self, pending)
        await _edit_original(pending.interaction, view)

    async def _show_outcome(self, interaction: Any, user_id: int, outcome: str, locale: str) -> None:
        with i18n.use_locale(locale):
            view = build_result_view(self, user_id, outcome, bot_name=self._bot_name(), commands=self.command_mentions())
        await _edit_original(interaction, view)

    async def cancel_authorization(self, interaction: discord.Interaction) -> None:
        user_id = interaction.user.id
        pending = self._pending_auth.pop(user_id, None)
        if pending is not None:
            pending.finished = True
            task = pending.task
            if task is not None and not task.done() and task is not asyncio.current_task():
                task.cancel()
        view = build_result_view(self, user_id, "cancelled", bot_name=self._bot_name(), commands=self.command_mentions())
        try:
            await interaction.response.edit_message(view=view)
        except discord.HTTPException:
            await _edit_original(interaction, view)

    async def _poll_authorization(self, pending: PendingAuthorization) -> None:
        outcome: Optional[str] = None
        try:
            outcome = await self._poll_until_done(pending)
        except asyncio.CancelledError:
            pending.finished = True
            raise
        except Exception as e:
            _log(f"Rich Presence authorization failed unexpectedly: {type(e).__name__}", level=logging.WARNING)
            outcome = "error"
        finally:
            if self._pending_auth.get(pending.user_id) is pending:
                self._pending_auth.pop(pending.user_id, None)
        pending.finished = True
        if outcome is not None:
            await self._show_outcome(pending.interaction, pending.user_id, outcome, pending.locale)

    async def _poll_until_done(self, pending: PendingAuthorization) -> Optional[str]:
        """依 Discord 給的 interval 輪詢；處理 authorization_pending、slow_down、過期與拒絕。"""
        while not pending.finished:
            remaining = pending.expires_at - self._wall()
            if remaining <= 0:
                return "expired"
            await asyncio.sleep(min(pending.interval, remaining))
            if pending.finished:
                return None
            if self._wall() >= pending.expires_at:
                return "expired"
            result = await self.api.exchange_device_code(pending.device_code)
            data = result.data if isinstance(result.data, dict) else {}
            if result.ok and isinstance(data.get("access_token"), str) and data.get("access_token"):
                if pending.finished:
                    await self._discard_tokens(data.get("access_token"), data.get("refresh_token"))
                    return None
                return await self._complete_authorization(pending, data)
            error = result.oauth_error
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                pending.interval += DEVICE_SLOW_DOWN_STEP_SECONDS
                continue
            if error == "expired_token":
                return "expired"
            if error == "access_denied":
                return "denied"
            if result.status == 429:
                pending.interval = max(pending.interval, _safe_float(result.retry_after, pending.interval))
                continue
            if result.temporary:
                continue
            _log(f"Rich Presence device authorization failed ({result.describe()})", level=logging.WARNING)
            return "error"
        return None

    async def _complete_authorization(self, pending: PendingAuthorization, data: dict) -> str:
        """驗證授權範圍、應用程式與帳號後才加密保存；任何一項不符都丟棄權杖。"""
        user_id = pending.user_id
        access_token = data.get("access_token")
        refresh_token = data.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            await self._discard_tokens(access_token, None)
            return "error"
        granted = scope_set(data.get("scope"))
        if not has_required_scopes(granted):
            await self._discard_tokens(access_token, refresh_token)
            return "scope_missing"
        me = await self.api.oauth_me(access_token)
        info = me.data if isinstance(me.data, dict) else {}
        if not me.ok:
            _log(f"Could not verify a Rich Presence authorization ({me.describe()})", level=logging.WARNING)
            await self._discard_tokens(access_token, refresh_token)
            return "error"
        application = info.get("application") if isinstance(info.get("application"), dict) else {}
        if str(application.get("id") or "") != str(self.application_id() or ""):
            await self._discard_tokens(access_token, refresh_token)
            return "app_mismatch"
        me_scopes = scope_set(info.get("scopes"))
        if me_scopes and not has_required_scopes(me_scopes):
            await self._discard_tokens(access_token, refresh_token)
            return "scope_missing"
        user = info.get("user") if isinstance(info.get("user"), dict) else None
        account_id = user.get("id") if user else None
        if account_id is None:
            profile = await self.api.users_me(access_token)
            if profile.ok and isinstance(profile.data, dict):
                account_id = profile.data.get("id")
        if str(account_id or "") != str(user_id):
            _log(f"Rejected a Rich Presence authorization for user {user_id}: a different Discord account approved it", level=logging.WARNING)
            await self._discard_tokens(access_token, refresh_token)
            return "mismatch"
        if pending.finished:
            # 驗證期間使用者按了取消：尊重取消，不保存
            await self._discard_tokens(access_token, refresh_token)
            return "cancelled"
        cipher = self._cipher()
        if cipher is None or self._store is None:
            await self._discard_tokens(access_token, refresh_token)
            return "error"
        credentials = {"access_token": access_token, "refresh_token": refresh_token, "token_type": str(data.get("token_type") or "Bearer")}
        expires_at = self._wall() + max(60, _safe_int(data.get("expires_in"), DEFAULT_TOKEN_LIFETIME_SECONDS))
        st = self._rt(user_id)
        async with st.lock:
            if pending.finished:
                await self._discard_tokens(access_token, refresh_token)
                return "cancelled"
            try:
                version = self._store.save_link(
                    user_id,
                    credentials=cipher.encrypt(credentials, user_id=user_id, purpose="credentials"),
                    application_id=str(application.get("id")),
                    scopes=" ".join(sorted(granted)),
                    expires_at=expires_at,
                    now=self._wall(),
                )
            except sqlite3.Error as e:
                _log(f"Failed to store a Rich Presence authorization: {type(e).__name__}", level=logging.ERROR)
                await self._discard_tokens(access_token, refresh_token)
                return "error"
            record = self._records.get(user_id)
            if record is None:
                record = PresenceRecord(user_id)
                self._records[user_id] = record
            record.status = STATUS_LINKED
            record.enabled = True
            record.intro_shown = True
            record.credential_version = version
            st.credentials = credentials
            st.credential_version = version
            st.expires_at = expires_at
            st.payload_level = 0
            st.failures = 0
            st.not_before = 0.0
        _log(f"User {user_id} linked Music Rich Presence")
        # 正在收聽的話立刻顯示
        self._touch(user_id, 0)
        return "success"

    def _should_revoke(self) -> bool:
        """撤銷會讓這個 application 對該使用者的所有權杖失效；與網站／Activity 共用 application 時預設不撤銷。"""
        mode = self._revoke_mode()
        if mode == "never":
            return False
        if mode == "always":
            return True
        bot_application = self._bot_application_id()
        return bot_application is not None and self.application_id() is not None and self.application_id() != bot_application

    async def _discard_tokens(self, access_token: Any, refresh_token: Any) -> None:
        if not self._should_revoke():
            return
        token = refresh_token if isinstance(refresh_token, str) and refresh_token else access_token
        if not isinstance(token, str) or not token:
            return
        hint = "refresh_token" if token is refresh_token else "access_token"
        result = await self.api.revoke(token, hint)
        if not result.ok:
            _log(f"Could not revoke a discarded Rich Presence authorization ({result.describe()})", level=logging.WARNING)

    # ---------- 使用者控制 ----------

    def status_info(self, user_id: int) -> dict[str, Any]:
        self._ensure_store()
        record = self._records.get(user_id)
        st = self._runtime.get(user_id)
        showing = st.sent_key[0] if st is not None and st.session_active and st.sent_key else None
        return {
            "feature": self.unavailable_reason(),
            "status": record.status if record is not None else STATUS_UNLINKED,
            "enabled": record.enabled if record is not None else True,
            "showing": showing,
        }

    async def disconnect(self, user_id: int) -> DisconnectResult:
        """清除目前的活動、刪除本地憑證；只有 Presence 使用獨立 application 時才撤銷 Discord 上的授權。"""
        if not self._ensure_store():
            return DisconnectResult("error")
        pending = self._pending_auth.pop(user_id, None)
        if pending is not None:
            pending.finished = True
            if pending.task is not None and not pending.task.done():
                pending.task.cancel()
        st = self._rt(user_id)
        revoked = False
        kept_grant = False
        async with st.lock:
            record = self._records.get(user_id)
            if record is None or record.status == STATUS_UNLINKED:
                return DisconnectResult("not_linked")
            credentials = None
            if record.status == STATUS_LINKED and self._cipher() is not None:
                credentials = await self._credentials(user_id, st, notify=False)
            self._load_session_token(user_id, st)
            if credentials is not None and st.session_active:
                result = await self.api.delete_session(credentials["access_token"], st.session_token)
                if not (result.ok or result.status == 404):
                    _log(f"Could not clear the headless session while unlinking ({result.describe()})", level=logging.WARNING)
            if credentials is not None:
                if self._should_revoke():
                    result = await self.api.revoke(credentials["refresh_token"], "refresh_token")
                    revoked = result.ok
                    if not result.ok:
                        _log(f"Could not revoke a Rich Presence authorization ({result.describe()})", level=logging.WARNING)
                else:
                    kept_grant = True
            try:
                self._store.clear_link(user_id, self._wall())
            except sqlite3.Error as e:
                _log(f"Failed to delete Rich Presence credentials: {type(e).__name__}", level=logging.ERROR)
                return DisconnectResult("error")
            record.status = STATUS_UNLINKED
            record.enabled = True
            record.credential_version += 1
            st.credentials = None
            st.credential_version = -1
            self._forget_session(user_id, st, persist=False)
            self._voice_home.pop(user_id, None)
        _log(f"User {user_id} unlinked Music Rich Presence")
        return DisconnectResult("done", revoked=revoked, kept_grant=kept_grant)

    async def set_enabled(self, user_id: int, enabled: bool) -> str:
        if not self._ensure_store():
            return "error"
        record = self._records.get(user_id)
        if record is None or record.status == STATUS_UNLINKED:
            return "not_linked"
        try:
            self._store.set_enabled(user_id, enabled, self._wall())
        except sqlite3.Error:
            return "error"
        record.enabled = enabled
        if self._queue is not None and not self._closed:
            self._touch(user_id, 0)
        return "enabled" if enabled else "disabled"

    # ---------- 關機 ----------

    async def shutdown(self, timeout: float = SHUTDOWN_CLEANUP_TIMEOUT_SECONDS) -> None:
        """取消授權輪詢與背景工作，並在時限內清掉所有還在顯示的活動。可重複呼叫。"""
        if self._closed:
            return
        self._closed = True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover
            loop = None
        handles = [st.handle for st in self._runtime.values()]
        handles += list(self._settle_handles.values()) + list(self._intro_handles.values())
        for handle in handles:
            if handle is None:
                continue
            try:
                handle.cancel()
            except Exception:
                pass
        for st in self._runtime.values():
            st.handle = None
        self._settle_handles.clear()
        self._intro_handles.clear()
        self._intro_pending.clear()
        for pending in list(self._pending_auth.values()):
            pending.finished = True
        self._pending_auth.clear()
        tasks = [*self._workers, *self._tasks, *self._auth_tasks]
        if self._keepalive_task is not None:
            tasks.append(self._keepalive_task)
        waitable = []
        for task in tasks:
            if task is None or task.done():
                continue
            try:
                task.cancel()
            except RuntimeError:
                continue
            if task.get_loop() is loop:
                waitable.append(task)
        if waitable:
            await asyncio.wait(waitable, timeout=2)
        targets = [(user_id, st) for user_id, st in list(self._runtime.items()) if st.session_active]
        if targets and self._store is not None and self._cipher() is not None:
            semaphore = asyncio.Semaphore(DEFAULT_MAX_CONCURRENCY)

            async def clear(user_id: int, st: _UserRuntime) -> None:
                async with semaphore:
                    await self._final_delete(user_id, st)

            try:
                await asyncio.wait_for(asyncio.gather(*(clear(user_id, st) for user_id, st in targets), return_exceptions=True), timeout)
            except asyncio.TimeoutError:
                _log("Timed out clearing Rich Presence sessions during shutdown", level=logging.WARNING)
        await self.http.close()

    async def _final_delete(self, user_id: int, st: _UserRuntime) -> None:
        try:
            credentials = await self._credentials(user_id, st, notify=False)
            if credentials is None:
                return
            result = await self.api.delete_session(credentials["access_token"], st.session_token)
            if result.ok or result.status == 404:
                self._forget_session(user_id, st)
        except Exception as e:
            _log(f"Could not clear a Rich Presence session during shutdown: {type(e).__name__}", level=logging.WARNING)

    # ---------- 測試與診斷 ----------

    async def wait_idle(self, timeout: float = 2.0, *, horizon: float = 0.5) -> None:
        """等到 horizon 秒內會觸發的更新、介紹與背景請求都處理完（不含退避中的重試與授權輪詢）。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            now = loop.time()
            busy = any(
                st.queued or st.running or (st.handle is not None and st.handle.when() - now < horizon)
                for st in self._runtime.values()
            )
            busy = busy or any(handle.when() - now < horizon for handle in self._intro_handles.values())
            busy = busy or any(not task.done() for task in self._tasks)
            if not busy:
                return
            await asyncio.sleep(0.005)
        raise TimeoutError("the Rich Presence manager did not become idle")


# ========== 模組層級入口（DynamicItem 與指令使用） ==========

_MANAGER: Optional[PresenceManager] = None


def set_manager(manager: Optional[PresenceManager]) -> None:
    global _MANAGER
    _MANAGER = manager


def get_manager() -> Optional[PresenceManager]:
    return _MANAGER


async def open_consent(interaction: discord.Interaction) -> None:
    manager = get_manager()
    if manager is None:
        await _send_ephemeral(interaction, content=t("music.presence.err.unavailable"))
        return
    await manager.open_consent(interaction)


async def show_status(interaction: discord.Interaction) -> None:
    manager = get_manager()
    if manager is None:
        await _send_ephemeral(interaction, content=t("music.presence.err.unavailable"))
        return
    view = build_status_view(manager.status_info(interaction.user.id), commands=manager.command_mentions())
    await _send_ephemeral(interaction, view=view)


async def run_disconnect(interaction: discord.Interaction) -> None:
    manager = get_manager()
    if manager is None:
        await _send_ephemeral(interaction, content=t("music.presence.err.unavailable"))
        return
    try:
        await interaction.response.defer(ephemeral=True, thinking=True)
    except discord.HTTPException:
        pass
    result = await manager.disconnect(interaction.user.id)
    if result.outcome == "not_linked":
        content = t("music.presence.disconnect.not_linked")
    elif result.outcome != "done":
        content = t("music.presence.result.error")
    else:
        lines = [t("music.presence.disconnect.done", bot=manager._bot_name())]
        if result.revoked:
            lines.append(t("music.presence.disconnect.revoked"))
        elif result.kept_grant:
            lines.append(f"-# {t('music.presence.disconnect.kept_grant')}")
        content = "\n".join(lines)
    await _send_ephemeral(interaction, content=content)


async def run_set_enabled(interaction: discord.Interaction, enabled: bool) -> None:
    manager = get_manager()
    if manager is None:
        await _send_ephemeral(interaction, content=t("music.presence.err.unavailable"))
        return
    outcome = await manager.set_enabled(interaction.user.id, enabled)
    if outcome == "not_linked":
        content = t("music.presence.toggle.not_linked", command=manager.command_mentions()["link"])
    elif outcome == "enabled":
        content = t("music.presence.toggle.enabled")
    elif outcome == "disabled":
        content = t("music.presence.toggle.disabled")
    else:
        content = t("music.presence.result.error")
    await _send_ephemeral(interaction, content=content)
