"""音樂 Rich Presence 的回歸測試。

所有 Discord 請求都由 FakeDiscord 模擬，沒有連到真正的 Discord。這些測試驗證的是本專案的
授權、排程、權杖與播放事件整合邏輯；它們不能證明 Discord 的實驗性 Headless Session 端點
在正式環境可用，那必須另外用真實測試帳號驗證（見 README.MusicPresence.md）。
"""
import asyncio
import base64
import importlib.util
import inspect
import itertools
import json
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from collections import defaultdict, deque
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord


DISCORD_DIR = Path(__file__).resolve().parents[1]
SETTINGS: dict = {}


def _load_music_module():
    fake_globalenv = types.ModuleType("globalenv")
    fake_globalenv.bot = MagicMock()
    fake_globalenv.bot.add_cog = AsyncMock()
    fake_globalenv.config = lambda key, default=None: SETTINGS.get(key, default)
    fake_globalenv.on_close_tasks = set()
    fake_globalenv.get_server_config = MagicMock()
    fake_globalenv.set_server_config = MagicMock(return_value=True)
    fake_globalenv.get_all_server_config_key = MagicMock(return_value={})

    fake_logger = types.ModuleType("logger")
    fake_logger.log = MagicMock()

    spec = importlib.util.spec_from_file_location("music_presence_test_module", DISCORD_DIR / "Music.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with patch.dict(sys.modules, {"globalenv": fake_globalenv, "logger": fake_logger}):
        # 用假的 logger 重新載入，才能檢查 log 內容
        sys.modules.pop("music_presence", None)
        spec.loader.exec_module(module)
    return module, fake_logger


music, fake_logger = _load_music_module()
mp = music.music_presence

APP_ID = 424242424242424242
OTHER_APP_ID = 515151515151515151
BOT_ID = 999
CLIENT_SECRET = "client-secret-value-0123456789abcdefghij"
KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()
FULL_SCOPES = "identify sdk.social_layer_presence"


# ========== 模擬的 Discord ==========

class FakeDiscord:
    """依路徑模擬 Discord HTTP；可為端點排入一次性的回應（狀態碼、內容或例外）。"""

    def __init__(self, app_id=APP_ID):
        self.app_id = app_id
        self.interval = 0.01
        self.requests = []
        self.queued = defaultdict(deque)
        self.tokens = {}
        self.refresh_tokens = {}
        self.devices = {}
        self.sessions = {}
        self.secrets = set()
        self.counter = itertools.count(1)
        self.delay = 0.0
        self.gate = None
        self.in_flight = 0
        self.max_in_flight = 0
        self.task_probe = None
        self.observed_tasks = []

    def _secret(self, prefix):
        value = f"{prefix}{next(self.counter):04d}" + prefix[0].upper() * 30
        self.secrets.add(value)
        return value

    def issue(self, user_id, scopes=FULL_SCOPES):
        access = self._secret("access")
        refresh = self._secret("refresh")
        self.tokens[access] = {"user_id": user_id, "scopes": scopes}
        self.refresh_tokens[refresh] = {"user_id": user_id, "scopes": scopes}
        return access, refresh

    def queue(self, path, *responses):
        self.queued[path].extend(responses)

    def approve(self, device_code, user_id, scopes=FULL_SCOPES):
        self.devices[device_code].update(status="approved", user_id=user_id, scopes=scopes)

    def to(self, path):
        return [request for request in self.requests if request.path == path]

    def activities(self):
        return [request.json["activities"][0] for request in self.to("/users/@me/headless-sessions")]

    def last_activity(self):
        return self.activities()[-1]

    async def transport(self, method, url, *, headers, json_body, form, auth):
        path = url[len(mp.API_BASE):]
        request = SimpleNamespace(method=method, path=path, headers=dict(headers), json=json_body, form=dict(form or {}), auth=auth)
        self.requests.append(request)
        if self.task_probe is not None:
            self.observed_tasks.append(self.task_probe())
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.gate is not None and path == "/users/@me/headless-sessions":
                await self.gate.wait()
            queued = self.queued.get(path)
            if queued:
                response = queued.popleft()
                if isinstance(response, BaseException):
                    raise response
                status, body = response[0], response[1]
                response_headers = response[2] if len(response) > 2 else {}
            else:
                status, body = self.handle(request)
                response_headers = {}
            return status, response_headers, json.dumps(body).encode() if body is not None else b""
        finally:
            self.in_flight -= 1

    def _bearer(self, request):
        return request.headers.get("Authorization", "").removeprefix("Bearer ")

    def handle(self, request):
        path = request.path
        if path == "/oauth2/device/authorize":
            device_code = self._secret("device")
            user_code = f"CODE{next(self.counter):04d}"
            self.devices[device_code] = {"status": "pending", "user_id": None, "scopes": FULL_SCOPES}
            return 200, {
                "device_code": device_code,
                "user_code": user_code,
                "verification_uri": "https://discord.com/activate",
                "verification_uri_complete": f"https://discord.com/activate?user_code={user_code}",
                "expires_in": 300,
                "interval": self.interval,
            }
        if path == "/oauth2/token":
            grant = request.form.get("grant_type")
            if grant == mp.DEVICE_GRANT_TYPE:
                device = self.devices.get(request.form.get("device_code"))
                if device is None:
                    return 400, {"error": "invalid_grant"}
                if device["status"] == "pending":
                    return 400, {"error": "authorization_pending"}
                if device["status"] == "denied":
                    return 400, {"error": "access_denied"}
                if device["status"] != "approved":
                    return 400, {"error": "invalid_grant"}
                device["status"] = "used"
                access, refresh = self.issue(device["user_id"], device["scopes"])
                return 200, {"access_token": access, "refresh_token": refresh, "expires_in": 604800, "scope": device["scopes"], "token_type": "Bearer"}
            if grant == "refresh_token":
                info = self.refresh_tokens.pop(request.form.get("refresh_token"), None)
                if info is None:
                    return 400, {"error": "invalid_grant", "error_description": "Invalid \"refresh_token\" in request."}
                access, refresh = self.issue(info["user_id"], info["scopes"])
                return 200, {"access_token": access, "refresh_token": refresh, "expires_in": 604800, "scope": info["scopes"], "token_type": "Bearer"}
            return 400, {"error": "unsupported_grant_type"}
        if path == "/oauth2/token/revoke":
            return 200, {}
        info = self.tokens.get(self._bearer(request))
        if info is None:
            return 401, {"message": "401: Unauthorized", "code": 0}
        if path == "/oauth2/@me":
            return 200, {"application": {"id": str(self.app_id)}, "scopes": info["scopes"].split(), "user": {"id": str(info["user_id"])}}
        if path == "/users/@me":
            return 200, {"id": str(info["user_id"])}
        if path == "/users/@me/headless-sessions":
            token = (request.json or {}).get("token")
            if token and token not in self.sessions:
                return 404, {"message": "Unknown Session", "code": 10000}
            if not token:
                token = self._secret("session") + ".signature"
                self.secrets.add(token)
            self.sessions[token] = {"user_id": info["user_id"], "activity": request.json["activities"][0]}
            return 200, {"activities": request.json["activities"], "token": token}
        if path == "/users/@me/headless-sessions/delete":
            self.sessions.pop((request.json or {}).get("token"), None)
            return 204, None
        return 404, {"message": "404: Not Found", "code": 0}


# ========== 共用的假物件 ==========

class FakeResponse:
    def __init__(self):
        self.done = False
        self.sent = []
        self.edited = []

    def is_done(self):
        return self.done

    async def send_message(self, *args, **kwargs):
        self.done = True
        self.sent.append(kwargs)

    async def defer(self, **kwargs):
        self.done = True

    async def edit_message(self, **kwargs):
        self.done = True
        self.edited.append(kwargs)


class FakeInteraction:
    def __init__(self, user, *, guild=None, channel=None):
        self.user = user if not isinstance(user, int) else SimpleNamespace(id=user)
        self.guild = guild
        self.channel = channel
        self.response = FakeResponse()
        self.followup = SimpleNamespace(send=AsyncMock())
        self.edits = []

    async def edit_original_response(self, **kwargs):
        self.edits.append(kwargs)

    async def original_response(self):
        return SimpleNamespace(id=1)


class FakeChannel:
    def __init__(self, channel_id):
        self.id = channel_id
        self.sent = []
        self.send = AsyncMock(side_effect=self._send)

    async def _send(self, *args, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(id=len(self.sent))


def components_text(view) -> str:
    return json.dumps(view.to_components(), ensure_ascii=False)


def make_snapshot(guild_id, listeners, **overrides):
    values = dict(
        guild_id=guild_id,
        listeners=frozenset(listeners),
        state=mp.STATE_PLAYING,
        title="Song",
        artist="Artist",
        url="https://www.youtube.com/watch?v=abc",
        artwork="https://i.ytimg.com/vi/abc/hqdefault.jpg",
        source="YouTube",
        length_ms=200_000,
        position_ms=0,
        rate=1.0,
    )
    values.update(overrides)
    return mp.PlaybackSnapshot(**values)


BOT_AVATAR_URL = "https://cdn.discordapp.com/avatars/42/abc.png?size=256"


class FakeAvatar:
    def __init__(self, url=BOT_AVATAR_URL):
        self.url = url

    def with_size(self, size):
        return self

    def with_static_format(self, fmt):
        return self


def make_bot(application_id=APP_ID):
    bot = MagicMock()
    bot.application_id = application_id
    bot.user = SimpleNamespace(id=BOT_ID, name="Yee", discriminator="1234", display_avatar=FakeAvatar())
    bot.get_user = MagicMock(return_value=None)
    bot.fetch_user = AsyncMock(side_effect=RuntimeError("no such user"))
    return bot


def http_error(cls=discord.HTTPException, status=403):
    return cls(MagicMock(status=status, reason="error"), "error")


class PresenceBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        SETTINGS.clear()
        SETTINGS.update({
            "music_presence_enabled": True,
            "music_presence_application_id": APP_ID,
            "music_presence_client_secret": CLIENT_SECRET,
            "music_presence_encryption_key": KEY,
        })
        environment = patch.dict(os.environ, {})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(mp.ENCRYPTION_KEY_ENV, None)
        for name, value in (
            ("MIN_UPDATE_INTERVAL_SECONDS", 0.0),
            ("DEVICE_MIN_INTERVAL_SECONDS", 0.01),
            ("DEVICE_SLOW_DOWN_STEP_SECONDS", 0.02),
        ):
            patcher = patch.object(mp, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "presence.db")
        self.fake = FakeDiscord()
        self.now = time.time()
        self.channel = FakeChannel(300)
        self.bot = make_bot()
        self.managers = []
        fake_logger.log.reset_mock()

    async def asyncTearDown(self):
        for manager in self.managers:
            await manager.shutdown(timeout=1)

    def make_manager(self):
        manager = mp.PresenceManager(
            bot=self.bot,
            config=lambda key, default=None: SETTINGS.get(key, default),
            # 保活時重新讀取播放狀態；這裡沿用最後一次 update_guild 的快照
            snapshot_provider=lambda guild_id: manager.guild_snapshot(guild_id),
            channel_provider=lambda guild_id: self.channel,
            db_path=self.db_path,
            http=mp.PresenceHTTP(transport=self.fake.transport),
            locale_resolver=lambda user_id: "en",
            wall_clock=lambda: self.now,
        )
        manager.debounce = 0
        manager.settle_delay = 60
        manager.intro_delay = 0
        self.managers.append(manager)
        return manager

    def link(self, manager, user_id, *, expires_in=604800, enabled=True):
        """直接保存一組有效授權（跳過 Device Flow）。"""
        access, refresh = self.fake.issue(user_id)
        version = manager._store.save_link(
            user_id,
            credentials=manager._cipher().encrypt(
                {"access_token": access, "refresh_token": refresh, "token_type": "Bearer"},
                user_id=user_id,
                purpose="credentials",
            ),
            application_id=str(APP_ID),
            scopes=FULL_SCOPES,
            expires_at=self.now + expires_in,
            now=self.now,
        )
        manager._records[user_id] = mp.PresenceRecord(user_id, mp.STATUS_LINKED, enabled, True, version)
        return access, refresh

    def row(self, user_id):
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(f"SELECT * FROM {mp.PresenceStore.TABLE} WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row is not None else None


class ManagerTestCase(PresenceBase):
    async def asyncSetUp(self):
        self.manager = self.make_manager()
        self.assertTrue(self.manager.start())
        mp.set_manager(self.manager)


# ========== 首次介紹 ==========

class IntroPromptTests(ManagerTestCase):
    async def test_intro_is_posted_once_per_user_and_survives_restart(self):
        self.manager.update_guild(100, make_snapshot(100, {1, 2}))
        self.manager.offer_intro(100)
        await self.manager.wait_idle()

        self.assertEqual(len(self.channel.sent), 1)
        message = self.channel.sent[0]
        text = components_text(message["view"])
        self.assertIn("<@1>", text)
        self.assertIn("<@2>", text)
        self.assertIn("music_presence:link", text, "the button is an interaction button, not a URL")
        self.assertNotIn('"url"', text)
        self.assertFalse(message["allowed_mentions"].users, "the prompt does not ping anyone")

        # 換歌、再次觸發都不會重發（即使沒有冷卻時間）
        self.manager._intro_cooldown.clear()
        self.manager.update_guild(100, make_snapshot(100, {1, 2}, title="Next song"))
        self.manager.offer_intro(100)
        await self.manager.wait_idle()
        self.assertEqual(len(self.channel.sent), 1)

        # 重新啟動後也不會再出現
        await self.manager.shutdown()
        restarted = self.make_manager()
        self.assertTrue(restarted.start())
        restarted.update_guild(100, make_snapshot(100, {1, 2}))
        restarted.offer_intro(100)
        await restarted.wait_idle()
        self.assertEqual(len(self.channel.sent), 1)

        # 新的聽眾還是會收到一次
        restarted.update_guild(100, make_snapshot(100, {1, 2, 3}))
        restarted.offer_intro(100, [3])
        await restarted.wait_idle()
        self.assertEqual(len(self.channel.sent), 2)
        text = components_text(self.channel.sent[1]["view"])
        self.assertIn("<@3>", text)
        self.assertNotIn("<@1>", text)

    async def test_joiners_are_batched_into_one_message_after_the_cooldown(self):
        self.manager.update_guild(100, make_snapshot(100, {1}))
        self.manager.offer_intro(100)
        await self.manager.wait_idle()
        self.assertEqual(len(self.channel.sent), 1)

        self.manager.update_guild(100, make_snapshot(100, {1, 2, 3}))
        self.manager.offer_intro(100, [2])
        self.manager.offer_intro(100, [3])
        await self.manager.wait_idle()
        self.assertEqual(len(self.channel.sent), 1, "a guild gets at most one prompt per cooldown window")

        self.manager._intro_cooldown[100] = 0
        await self.manager._flush_intro(100)
        self.assertEqual(len(self.channel.sent), 2)
        text = components_text(self.channel.sent[1]["view"])
        self.assertIn("<@2>", text)
        self.assertIn("<@3>", text)

    async def test_linked_idle_and_departed_listeners_are_skipped(self):
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1, 2}, state=mp.STATE_IDLE))
        self.manager.offer_intro(100, [1, 2])
        await self.manager.wait_idle()
        self.assertEqual(self.channel.sent, [], "nobody is listening while the session is idle")

        self.manager.update_guild(100, make_snapshot(100, {1}))
        self.manager.offer_intro(100, [1, 2])
        await self.manager.wait_idle()
        self.assertEqual(self.channel.sent, [], "1 is already linked and 2 left before the prompt was posted")

    async def test_failed_delivery_is_not_counted_as_shown(self):
        self.channel.send.side_effect = http_error()
        self.manager.update_guild(100, make_snapshot(100, {1}))
        self.manager.offer_intro(100)
        await self.manager.wait_idle()
        self.assertIsNone(self.row(1)["intro_shown_at"])

        self.channel.send.side_effect = self.channel._send
        self.manager._intro_cooldown.clear()
        self.manager.offer_intro(100)
        await self.manager.wait_idle()
        self.assertEqual(len(self.channel.sent), 1)
        self.assertIsNotNone(self.row(1)["intro_shown_at"])

    async def test_slash_command_listener_gets_a_private_intro_instead(self):
        guild = SimpleNamespace(id=100)
        self.manager.update_guild(100, make_snapshot(100, {1, 2}))
        interaction = FakeInteraction(1, guild=guild)

        self.assertTrue(await self.manager.offer_intro_ephemeral(interaction))
        kwargs = interaction.followup.send.await_args.kwargs
        self.assertTrue(kwargs["ephemeral"])
        self.assertFalse(await self.manager.offer_intro_ephemeral(FakeInteraction(1, guild=guild)), "only once")

        self.manager.offer_intro(100)
        await self.manager.wait_idle()
        text = components_text(self.channel.sent[0]["view"])
        self.assertIn("<@2>", text)
        self.assertNotIn("<@1>", text)

    async def test_introduction_stays_available_through_the_link_command(self):
        self.manager.update_guild(100, make_snapshot(100, {1}))
        self.manager.offer_intro(100)
        await self.manager.wait_idle()

        interaction = FakeInteraction(1)
        await mp.open_consent(interaction)
        sent = interaction.response.sent[0]
        self.assertTrue(sent["ephemeral"])
        self.assertIn("sdk.social_layer_presence", components_text(sent["view"]))
        self.assertEqual(self.fake.to("/oauth2/device/authorize"), [], "opening the explanation never starts OAuth2")


# ========== 私人授權流程 ==========

class AuthorizationTests(ManagerTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # 正式環境由互動事件設定語系；測試固定用英文，方便比對訊息
        token = mp.i18n.push_locale("en")
        self.addCleanup(mp.i18n.reset_locale, token)

    async def start_flow(self, user_id):
        interaction = FakeInteraction(user_id)
        await self.manager.begin_authorization(interaction)
        return interaction, self.manager._pending_auth[user_id]

    async def test_public_button_opens_a_private_consent_screen_only(self):
        interaction = FakeInteraction(1)
        await mp.PresenceLinkButton("link").callback(interaction)
        sent = interaction.response.sent[0]
        self.assertTrue(sent["ephemeral"])
        text = components_text(sent["view"])
        for fragment in ("sdk.social_layer_presence", "`/music-presence disable`", "`/music-presence disconnect`"):
            self.assertIn(fragment, text)
        self.assertEqual(self.fake.to("/oauth2/device/authorize"), [])

    async def test_two_users_clicking_the_same_button_get_independent_authorizations(self):
        first, first_pending = await self.start_flow(1)
        second, second_pending = await self.start_flow(2)

        requests = self.fake.to("/oauth2/device/authorize")
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0].form["scope"], FULL_SCOPES)
        self.assertEqual(requests[0].auth.login, str(APP_ID))
        self.assertNotEqual(first_pending.device_code, second_pending.device_code)
        self.assertNotEqual(first_pending.user_code, second_pending.user_code)
        first_text = components_text(first.edits[-1]["view"])
        self.assertIn(first_pending.user_code, first_text)
        self.assertNotIn(second_pending.user_code, first_text)
        self.assertIn(second_pending.user_code, components_text(second.edits[-1]["view"]))

        # 同一個人重複點擊：沿用同一組授權碼，不會同時有兩個進行中的請求
        again = FakeInteraction(1)
        await self.manager.begin_authorization(again)
        self.assertEqual(len(self.fake.to("/oauth2/device/authorize")), 2)
        self.assertIs(self.manager._pending_auth[1], first_pending)
        self.assertIn(first_pending.user_code, components_text(again.edits[-1]["view"]))

        self.fake.approve(first_pending.device_code, 1)
        self.fake.approve(second_pending.device_code, 2)
        await asyncio.wait_for(asyncio.gather(first_pending.task, second_pending.task), 2)

        self.assertEqual(self.manager._records[1].status, mp.STATUS_LINKED)
        self.assertEqual(self.manager._records[2].status, mp.STATUS_LINKED)
        self.assertIn("Linked!", components_text(again.edits[-1]["view"]), "the newest message for that user is updated")
        self.assertEqual(self.manager._pending_auth, {})

    async def test_account_mismatch_is_rejected(self):
        interaction, pending = await self.start_flow(1)
        self.fake.approve(pending.device_code, 77)
        await asyncio.wait_for(pending.task, 2)

        self.assertNotEqual(self.manager._records.get(1, mp.PresenceRecord(1)).status, mp.STATUS_LINKED)
        row = self.row(1)
        self.assertTrue(row is None or row["credentials"] is None)
        self.assertIn("different Discord account", components_text(interaction.edits[-1]["view"]))
        self.assertEqual(self.fake.to("/oauth2/token/revoke"), [], "the shared application grant is not revoked")

    async def test_mismatch_on_a_dedicated_application_revokes_the_discarded_grant(self):
        SETTINGS["music_presence_application_id"] = OTHER_APP_ID
        self.fake.app_id = OTHER_APP_ID
        interaction, pending = await self.start_flow(1)
        self.fake.approve(pending.device_code, 77)
        await asyncio.wait_for(pending.task, 2)
        self.assertEqual(len(self.fake.to("/oauth2/token/revoke")), 1)

    async def test_missing_scope_is_rejected(self):
        interaction, pending = await self.start_flow(1)
        self.fake.approve(pending.device_code, 1, scopes="identify")
        await asyncio.wait_for(pending.task, 2)
        self.assertNotIn(1, {user_id for user_id, record in self.manager._records.items() if record.status == mp.STATUS_LINKED})
        self.assertIn("didn't grant", components_text(interaction.edits[-1]["view"]))

    async def test_wrong_application_is_rejected(self):
        self.fake.app_id = 123
        interaction, pending = await self.start_flow(1)
        self.fake.approve(pending.device_code, 1)
        await asyncio.wait_for(pending.task, 2)
        self.assertIn("different app", components_text(interaction.edits[-1]["view"]))

    async def test_cancellation_stops_polling_and_saves_nothing(self):
        interaction, pending = await self.start_flow(1)
        cancel = FakeInteraction(1)
        await self.manager.cancel_authorization(cancel)
        await asyncio.gather(pending.task, return_exceptions=True)

        self.assertTrue(pending.task.cancelled())
        self.assertNotIn(1, self.manager._pending_auth)
        self.assertIn("cancelled", components_text(cancel.response.edited[-1]["view"]))
        polls = len(self.fake.to("/oauth2/token"))
        self.fake.approve(pending.device_code, 1)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.fake.to("/oauth2/token")), polls)
        self.assertIsNone(self.row(1))

    async def test_expiration_ends_the_flow(self):
        interaction, pending = await self.start_flow(1)
        self.now += 301
        await asyncio.wait_for(pending.task, 2)
        self.assertIn("expired", components_text(interaction.edits[-1]["view"]))
        self.assertNotIn(1, self.manager._pending_auth)

    async def test_denied_authorization_changes_nothing(self):
        interaction, pending = await self.start_flow(1)
        self.fake.devices[pending.device_code]["status"] = "denied"
        await asyncio.wait_for(pending.task, 2)
        self.assertIn("declined", components_text(interaction.edits[-1]["view"]))
        self.assertIsNone(self.row(1))

    async def test_slow_down_increases_the_polling_interval(self):
        self.fake.queue("/oauth2/token", (400, {"error": "slow_down"}))
        interaction, pending = await self.start_flow(1)
        initial = pending.interval
        for _ in range(100):
            if pending.interval > initial:
                break
            await asyncio.sleep(0.01)
        self.assertAlmostEqual(pending.interval, initial + mp.DEVICE_SLOW_DOWN_STEP_SECONDS)
        self.fake.approve(pending.device_code, 1)
        await asyncio.wait_for(pending.task, 2)
        self.assertEqual(self.manager._records[1].status, mp.STATUS_LINKED)

    async def test_linking_while_listening_shows_the_song_immediately(self):
        self.manager.update_guild(100, make_snapshot(100, {1}, title="Already playing"))
        await self.manager.wait_idle()
        self.assertEqual(self.fake.activities(), [], "nothing is sent before the user links")

        interaction, pending = await self.start_flow(1)
        self.fake.approve(pending.device_code, 1)
        await asyncio.wait_for(pending.task, 2)
        await self.manager.wait_idle()
        self.assertEqual(self.fake.last_activity()["details"], "Already playing")


# ========== 活動內容與排程 ==========

class ActivityTests(ManagerTestCase):
    async def test_activity_payload(self):
        self.link(self.manager, 1)
        snapshot = make_snapshot(100, {1}, position_ms=50_000)
        self.manager.update_guild(100, snapshot)
        await self.manager.wait_idle()

        request = self.fake.to("/users/@me/headless-sessions")[0]
        self.assertTrue(request.headers["Authorization"].startswith("Bearer "))
        activity = request.json["activities"][0]
        self.assertEqual(activity["type"], 2)
        self.assertEqual(activity["name"], "Yee")
        self.assertEqual(activity["application_id"], str(APP_ID))
        self.assertEqual(activity["platform"], "desktop")
        self.assertEqual((activity["details"], activity["state"]), ("Song", "Artist"))
        self.assertEqual(activity["status_display_type"], 2)
        self.assertEqual(activity["details_url"], snapshot.url)
        self.assertEqual(activity["assets"], {
            "large_image": snapshot.artwork,
            "large_text": "1 person listening",
            "small_image": BOT_AVATAR_URL,
            "small_text": "Yee#1234",
        })
        timestamps = activity["timestamps"]
        self.assertEqual(timestamps["end"] - timestamps["start"], 200_000)
        self.assertAlmostEqual(timestamps["start"], int(snapshot.captured_at * 1000) - 50_000, delta=1)

    async def test_listener_count_and_bot_avatar_fallback(self):
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1, 2, 3}, artwork=None))
        await self.manager.wait_idle()
        self.assertEqual(
            self.fake.last_activity()["assets"],
            {"large_image": BOT_AVATAR_URL, "large_text": "3 people listening"},
            "without artwork the bot avatar becomes the large image (no duplicate small image)",
        )

        # 有人離開語音頻道：人數變了就更新
        self.manager.update_guild(100, make_snapshot(100, {1, 2}, artwork=None))
        await self.manager.wait_idle()
        self.assertEqual(self.fake.last_activity()["assets"]["large_text"], "2 people listening")

    async def test_bot_without_legacy_tag_shows_only_its_name(self):
        self.bot.user.discriminator = "0"
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        self.assertEqual(self.fake.last_activity()["assets"]["small_text"], "Yee")

    async def test_paused_live_and_radio_activities_have_no_misleading_countdown(self):
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1}, state=mp.STATE_PAUSED))
        await self.manager.wait_idle()
        paused = self.fake.last_activity()
        self.assertNotIn("timestamps", paused)
        self.assertEqual(paused["state"], "⏸️ Paused · Artist")

        self.manager.update_guild(100, make_snapshot(100, {1}, title="Live", is_stream=True, length_ms=0, position_ms=10_000))
        await self.manager.wait_idle()
        live = self.fake.last_activity()
        self.assertEqual(set(live["timestamps"]), {"start"}, "a stream only shows elapsed time")

        self.manager.update_guild(100, make_snapshot(100, {1}, title="On air", station="LISTEN.moe", is_stream=True, length_ms=0))
        await self.manager.wait_idle()
        radio = self.fake.last_activity()
        self.assertNotIn("timestamps", radio, "no song length known -> no timestamps")
        self.assertEqual(radio["state"], "Artist · 📻 LISTEN.moe")

    async def test_playback_speed_scales_the_timestamps(self):
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1}, rate=1.25, position_ms=100_000))
        await self.manager.wait_idle()
        timestamps = self.fake.last_activity()["timestamps"]
        self.assertEqual(timestamps["end"] - timestamps["start"], 160_000)

    async def test_unchanged_state_is_not_resent_until_keepalive(self):
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        self.manager._keepalive_tick()
        await self.manager.wait_idle()
        requests = self.fake.to("/users/@me/headless-sessions")
        self.assertEqual(len(requests), 1, "identical updates and an early keepalive tick send nothing")

        st = self.manager._runtime[1]
        st.sent_at -= mp.DEFAULT_KEEPALIVE_SECONDS + 1
        self.manager._keepalive_tick()
        await self.manager.wait_idle()
        requests = self.fake.to("/users/@me/headless-sessions")
        self.assertEqual(len(requests), 2)
        first_token = st.session_token
        self.assertEqual(requests[1].json["token"], first_token, "the keepalive reuses the session token")

    async def test_bursts_respect_the_minimum_update_interval(self):
        self.link(self.manager, 1)
        with patch.object(mp, "MIN_UPDATE_INTERVAL_SECONDS", 4.0):
            self.manager.update_guild(100, make_snapshot(100, {1}, title="One"))
            await self.manager.wait_idle()
            self.manager.update_guild(100, make_snapshot(100, {1}, title="Two"))
            await self.manager.wait_idle()
            self.assertEqual(len(self.fake.activities()), 1)
            handle = self.manager._runtime[1].handle
            self.assertIsNotNone(handle, "the newer state is scheduled, not dropped")
            self.assertGreater(handle.when() - asyncio.get_running_loop().time(), 3)

    async def test_session_token_is_reused_after_a_restart(self):
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        token = self.manager._runtime[1].session_token

        # 模擬當機：不經過 shutdown（不會刪除 session）直接換一個新的管理器
        crashed = self.manager
        crashed._closed = True
        restarted = self.make_manager()
        self.assertTrue(restarted.start())
        restarted.update_guild(100, make_snapshot(100, {1}, title="After restart"))
        await restarted.wait_idle()
        last = self.fake.to("/users/@me/headless-sessions")[-1]
        self.assertEqual(last.json["token"], token)
        self.assertEqual(len(self.fake.sessions), 1, "no second, duplicate activity")

    async def test_expired_headless_session_is_recreated_without_reconnecting(self):
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        self.fake.sessions.clear()  # Discord 在 20 分鐘後刪掉了 session

        self.manager.update_guild(100, make_snapshot(100, {1}, title="Later"))
        await self.manager.wait_idle()
        requests = self.fake.to("/users/@me/headless-sessions")
        self.assertIn("token", requests[1].json)
        self.assertNotIn("token", requests[2].json)
        self.assertEqual(self.manager._records[1].status, mp.STATUS_LINKED)
        self.assertEqual(self.channel.sent, [])

    async def test_rejected_fields_are_dropped_instead_of_failing(self):
        self.link(self.manager, 1)
        self.fake.queue("/users/@me/headless-sessions", (400, {
            "code": 50035,
            "message": "Invalid Form Body",
            "errors": {"activities": {"0": {"status_display_type": {"_errors": [{"code": "BASE_TYPE_BAD"}]}}}},
        }))
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        first, second = self.fake.activities()
        self.assertIn("status_display_type", first)
        self.assertNotIn("status_display_type", second)
        self.assertNotIn("details_url", second)
        self.assertIn("assets", second)
        self.assertTrue(self.manager._runtime[1].session_active)

    async def test_stale_events_and_cross_guild_moves(self):
        self.link(self.manager, 1)
        self.manager.note_voice_state(1, 100, True)
        self.manager.update_guild(100, make_snapshot(100, {1}, title="Song A"))
        await self.manager.wait_idle()
        self.assertEqual(self.fake.last_activity()["details"], "Song A")

        # 移到另一個伺服器：B 的加入事件先到
        self.manager.note_voice_state(1, 200, True)
        self.manager.update_guild(200, make_snapshot(200, {1}, title="Song B"))
        await self.manager.wait_idle()
        self.assertEqual(self.fake.last_activity()["details"], "Song B")
        count = len(self.fake.requests)

        # A 遲到的事件（成員快取還沒更新）不會把活動搶回去
        self.manager.update_guild(100, make_snapshot(100, {1}, title="Song A2"))
        await self.manager.wait_idle()
        self.assertEqual(len(self.fake.requests), count)

        # A 的離開事件也不會刪掉 B 建立的活動
        self.manager.note_voice_state(1, 100, False)
        self.manager.update_guild(100, make_snapshot(100, set(), title="Song A2"))
        await self.manager.wait_idle()
        self.assertEqual(self.fake.to("/users/@me/headless-sessions/delete"), [])
        self.assertEqual(len(self.fake.sessions), 1)

        self.manager.note_voice_state(1, 200, False)
        self.manager.update_guild(200, make_snapshot(200, set(), title="Song B"))
        await self.manager.wait_idle()
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 1)

    async def test_a_newer_state_wins_over_an_in_flight_request(self):
        self.link(self.manager, 1)
        self.fake.gate = asyncio.Event()
        self.manager.update_guild(100, make_snapshot(100, {1}, title="Old"))
        for _ in range(100):
            if self.fake.to("/users/@me/headless-sessions"):
                break
            await asyncio.sleep(0.005)
        self.manager.update_guild(100, make_snapshot(100, {1}, title="New"))
        self.fake.gate.set()
        await self.manager.wait_idle()
        self.assertEqual([activity["details"] for activity in self.fake.activities()], ["Old", "New"])

    async def test_background_work_is_bounded(self):
        SETTINGS["music_presence_max_concurrency"] = 2
        await self.manager.shutdown()
        manager = self.make_manager()
        self.assertTrue(manager.start())
        self.assertEqual(len(manager._workers), 2)
        users = range(1, 11)
        for user_id in users:
            self.link(manager, user_id)
        self.fake.delay = 0.02
        manager.update_guild(100, make_snapshot(100, set(users)))
        await manager.wait_idle(timeout=5)
        self.assertEqual(len(self.fake.activities()), 10)
        self.assertLessEqual(self.fake.max_in_flight, 2)

    async def test_user_toggle_and_global_flag(self):
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()

        self.assertEqual(await self.manager.set_enabled(1, False), "disabled")
        await self.manager.wait_idle()
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 1)
        self.assertEqual(self.row(1)["enabled"], 0)

        self.assertEqual(await self.manager.set_enabled(1, True), "enabled")
        await self.manager.wait_idle()
        self.assertEqual(len(self.fake.activities()), 2)

        # 執行中把整個功能關掉：清掉活動、之後的事件不再處理
        SETTINGS["music_presence_enabled"] = False
        self.manager._keepalive_tick()
        await self.manager.wait_idle()
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 2)
        count = len(self.fake.requests)
        self.manager.update_guild(100, make_snapshot(100, {1}, title="Ignored"))
        await self.manager.wait_idle()
        self.assertEqual(len(self.fake.requests), count)


# ========== 權杖與重新連結 ==========

class TokenTests(ManagerTestCase):
    def dm_target(self):
        user = SimpleNamespace(send=AsyncMock())
        self.bot.get_user.return_value = user
        return user

    async def test_expiring_token_is_refreshed_and_the_rotated_token_persisted(self):
        old_access, old_refresh = self.link(self.manager, 1, expires_in=60)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()

        refresh = self.fake.to("/oauth2/token")
        self.assertEqual(len(refresh), 1)
        self.assertEqual(refresh[0].form["refresh_token"], old_refresh)
        update = self.fake.to("/users/@me/headless-sessions")[0]
        self.assertNotEqual(update.headers["Authorization"], f"Bearer {old_access}")

        stored = self.manager._cipher().decrypt(self.manager._store.load_credentials(1)["credentials"], user_id=1, purpose="credentials")
        self.assertNotEqual(stored["refresh_token"], old_refresh)
        self.assertIn(stored["refresh_token"], self.fake.refresh_tokens, "the rotated refresh token is the one stored")

        restarted = self.make_manager()
        self.assertTrue(restarted.start())
        credentials = await restarted._credentials(1, restarted._rt(1))
        self.assertEqual(credentials["refresh_token"], stored["refresh_token"])

    async def test_expired_access_token_is_refreshed_once_without_notifying(self):
        user = self.dm_target()
        access, _ = self.link(self.manager, 1)
        self.fake.tokens.pop(access)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()

        statuses = [request.path for request in self.fake.requests]
        self.assertEqual(statuses, ["/users/@me/headless-sessions", "/oauth2/token", "/users/@me/headless-sessions"])
        self.assertTrue(self.manager._runtime[1].session_active)
        self.assertEqual(self.manager._records[1].status, mp.STATUS_LINKED)
        user.send.assert_not_awaited()
        self.assertEqual(self.channel.sent, [])

    async def test_revoked_authorization_needs_reconnect_and_notifies_only_once(self):
        user = self.dm_target()
        access, refresh = self.link(self.manager, 1)
        self.fake.tokens.pop(access)
        self.fake.refresh_tokens.pop(refresh)

        # 兩個伺服器同時送來事件（成員快取還沒更新）
        self.manager.update_guild(100, make_snapshot(100, {1}))
        self.manager.update_guild(200, make_snapshot(200, {1}))
        await self.manager.wait_idle()

        self.assertEqual(self.manager._records[1].status, mp.STATUS_RECONNECT)
        self.assertEqual(len(self.fake.to("/oauth2/token")), 1)
        user.send.assert_awaited_once()
        self.assertIn("music_presence:reconnect", components_text(user.send.await_args.kwargs["view"]))
        row = self.row(1)
        self.assertEqual(row["status"], mp.STATUS_RECONNECT)
        self.assertIsNone(row["credentials"])

        count = len(self.fake.requests)
        self.manager.update_guild(100, make_snapshot(100, {1}, title="More music"))
        await self.manager.wait_idle()
        self.assertEqual(len(self.fake.requests), count, "invalid credentials are not retried")

        restarted = self.make_manager()
        self.assertTrue(restarted.start())
        restarted.update_guild(100, make_snapshot(100, {1}))
        await restarted.wait_idle()
        self.assertEqual(len(self.fake.requests), count)
        user.send.assert_awaited_once()

    async def test_reconnect_notice_falls_back_to_the_music_channel(self):
        user = self.dm_target()
        user.send.side_effect = http_error(discord.Forbidden)
        access, refresh = self.link(self.manager, 1)
        self.fake.tokens.pop(access)
        self.fake.refresh_tokens.pop(refresh)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()

        self.assertEqual(len(self.channel.sent), 1)
        message = self.channel.sent[0]
        self.assertIn("<@1>", components_text(message["view"]))
        self.assertEqual([member.id for member in message["allowed_mentions"].users], [1])

    async def test_reconnecting_clears_the_reconnect_state(self):
        access, refresh = self.link(self.manager, 1)
        self.fake.tokens.pop(access)
        self.fake.refresh_tokens.pop(refresh)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        self.assertEqual(self.manager._records[1].status, mp.STATUS_RECONNECT)

        interaction = FakeInteraction(1)
        await mp.PresenceLinkButton("reconnect").callback(interaction)
        self.assertTrue(interaction.response.sent[0]["ephemeral"])
        await self.manager.begin_authorization(interaction)
        pending = self.manager._pending_auth[1]
        self.fake.approve(pending.device_code, 1)
        await asyncio.wait_for(pending.task, 2)
        await self.manager.wait_idle()

        self.assertEqual(self.manager._records[1].status, mp.STATUS_LINKED)
        self.assertIsNone(self.row(1)["reconnect_notified_at"])
        self.assertTrue(self.manager._runtime[1].session_active)

    async def test_temporary_failures_do_not_invalidate_the_authorization(self):
        user = self.dm_target()
        self.link(self.manager, 1, expires_in=60)
        st = self.manager._rt(1)
        failures = (
            (500, {"message": "Internal Server Error"}),
            aiohttp.ClientConnectionError("connection reset"),
            asyncio.TimeoutError(),
            (429, {"retry_after": 30, "global": False}),
        )
        self.manager.update_guild(100, make_snapshot(100, {1}))
        for failure in failures:
            self.fake.queue("/oauth2/token", failure)
            st.not_before = 0
            self.manager._touch(1, 0)
            await self.manager.wait_idle()
            self.assertEqual(self.manager._records[1].status, mp.STATUS_LINKED, failure)
            self.assertGreater(st.not_before, time.monotonic(), "the next attempt is backed off")
        self.assertGreaterEqual(st.not_before, time.monotonic() + 29, "retry-after is respected")

        self.fake.queue("/users/@me/headless-sessions", (503, None))
        st.not_before = 0
        self.manager._touch(1, 0)
        await self.manager.wait_idle()
        self.assertEqual(self.manager._records[1].status, mp.STATUS_LINKED)

        st.not_before = 0
        self.manager._touch(1, 0)
        await self.manager.wait_idle()
        self.assertTrue(st.session_active)
        user.send.assert_not_awaited()
        self.assertEqual(self.channel.sent, [])
        self.assertEqual(self.row(1)["status"], mp.STATUS_LINKED)

    async def test_bad_client_secret_is_not_blamed_on_the_user(self):
        user = self.dm_target()
        self.link(self.manager, 1, expires_in=60)
        self.fake.queue("/oauth2/token", (401, {"error": "invalid_client"}))
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        self.assertEqual(self.manager._records[1].status, mp.STATUS_LINKED)
        self.assertGreater(self.manager._circuit_remaining("oauth"), 0)
        user.send.assert_not_awaited()

    async def test_forbidden_endpoint_with_a_valid_grant_pauses_instead_of_unlinking(self):
        user = self.dm_target()
        self.link(self.manager, 1)
        self.fake.queue("/users/@me/headless-sessions", (403, {"message": "Missing Access", "code": 50001}))
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        self.assertEqual(self.manager._records[1].status, mp.STATUS_LINKED)
        self.assertGreater(self.manager._circuit_remaining("activity"), 0)
        self.assertEqual(len(self.fake.to("/oauth2/@me")), 1)
        user.send.assert_not_awaited()

    async def test_removed_endpoint_pauses_all_updates(self):
        self.link(self.manager, 1)
        self.fake.queue("/users/@me/headless-sessions", (404, {"message": "404: Not Found", "code": 0}))
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        self.assertGreater(self.manager._circuit_remaining("activity"), 3600)
        self.assertEqual(self.manager._records[1].status, mp.STATUS_LINKED)


# ========== 解除連結、關機與資料保護 ==========

class LifecycleTests(ManagerTestCase):
    async def test_disconnect_clears_the_session_and_local_credentials(self):
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()

        result = await self.manager.disconnect(1)
        self.assertEqual(result.outcome, "done")
        self.assertFalse(result.revoked)
        self.assertTrue(result.kept_grant, "the bot application is shared with the website, so it is not revoked")
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 1)
        self.assertEqual(self.fake.to("/oauth2/token/revoke"), [])
        row = self.row(1)
        self.assertEqual(row["status"], mp.STATUS_UNLINKED)
        self.assertIsNone(row["credentials"])
        self.assertIsNone(row["session_token"])
        self.assertIsNotNone(row["intro_shown_at"], "the introduction is not shown again")

        count = len(self.fake.requests)
        self.manager.update_guild(100, make_snapshot(100, {1}, title="Next"))
        await self.manager.wait_idle()
        self.assertEqual(len(self.fake.requests), count)
        self.assertEqual((await self.manager.disconnect(1)).outcome, "not_linked")

    async def test_disconnect_revokes_a_dedicated_presence_application(self):
        SETTINGS["music_presence_application_id"] = OTHER_APP_ID
        self.fake.app_id = OTHER_APP_ID
        _, refresh = self.link(self.manager, 1)
        result = await self.manager.disconnect(1)
        self.assertTrue(result.revoked)
        revoke = self.fake.to("/oauth2/token/revoke")
        self.assertEqual(len(revoke), 1)
        self.assertEqual(revoke[0].form["token"], refresh)
        self.assertEqual(revoke[0].auth.login, str(OTHER_APP_ID))

    async def test_shutdown_clears_sessions_and_cancels_authorizations(self):
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        interaction = FakeInteraction(2)
        await self.manager.begin_authorization(interaction)
        pending = self.manager._pending_auth[2]

        await self.manager.shutdown()
        self.assertTrue(pending.task.done())
        self.assertEqual(self.manager._pending_auth, {})
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 1)
        self.assertEqual(self.fake.sessions, {})
        self.assertTrue(all(task.done() for task in self.manager._workers))

        count = len(self.fake.requests)
        self.manager.update_guild(100, make_snapshot(100, {1}, title="After shutdown"))
        await asyncio.sleep(0.02)
        self.assertEqual(len(self.fake.requests), count)

    async def test_credentials_are_encrypted_at_rest(self):
        access, refresh = self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        session_token = self.manager._runtime[1].session_token

        raw = Path(self.db_path).read_bytes()
        for secret in (access, refresh, session_token):
            self.assertNotIn(secret.encode(), raw)
        blob = self.manager._store.load_credentials(1)["credentials"]
        with self.assertRaises(mp.CredentialError):
            self.manager._cipher().decrypt(blob, user_id=2, purpose="credentials")
        other_key = mp.CredentialCipher(bytes(32))
        with self.assertRaises(mp.CredentialError):
            other_key.decrypt(blob, user_id=1, purpose="credentials")

    async def test_unusable_configuration_disables_the_feature(self):
        SETTINGS["music_presence_encryption_key"] = ""
        manager = self.make_manager()
        self.assertFalse(manager.start())
        self.assertEqual(manager.unavailable_reason(), "key_missing")
        mp.set_manager(manager)
        interaction = FakeInteraction(1)
        await mp.open_consent(interaction)
        self.assertEqual(interaction.response.sent[0]["content"], mp.t("music.presence.err.unavailable"))
        self.assertTrue(interaction.response.sent[0]["ephemeral"])

        SETTINGS["music_presence_enabled"] = False
        self.assertEqual(manager.unavailable_reason(), "disabled")
        self.assertFalse(manager.ready())

    async def test_status_view_reflects_the_link(self):
        self.link(self.manager, 1)
        self.manager.update_guild(100, make_snapshot(100, {1}, title="Status song"))
        await self.manager.wait_idle()
        interaction = FakeInteraction(1)
        await mp.show_status(interaction)
        text = components_text(interaction.response.sent[0]["view"])
        self.assertIn("Status song", text)
        self.assertTrue(interaction.response.sent[0]["ephemeral"])

    async def test_secrets_never_reach_logs_or_public_messages(self):
        user = SimpleNamespace(send=AsyncMock(side_effect=http_error(discord.Forbidden)))
        self.bot.get_user.return_value = user
        # 完整授權、一次失敗的授權、暫時錯誤與最後的失效，讓各種 log 都跑過一遍
        interaction = FakeInteraction(1)
        await self.manager.begin_authorization(interaction)
        pending = self.manager._pending_auth[1]
        self.fake.approve(pending.device_code, 1)
        await asyncio.wait_for(pending.task, 2)
        other = FakeInteraction(2)
        await self.manager.begin_authorization(other)
        other_pending = self.manager._pending_auth[2]
        self.fake.approve(other_pending.device_code, 99)
        await asyncio.wait_for(other_pending.task, 2)

        self.manager.update_guild(100, make_snapshot(100, {1}))
        await self.manager.wait_idle()
        self.fake.queue("/users/@me/headless-sessions", (502, {"message": "Bad Gateway"}))
        self.manager.update_guild(100, make_snapshot(100, {1}, title="Second"))
        await self.manager.wait_idle()
        for token in list(self.fake.tokens):
            self.fake.tokens.pop(token)
        self.fake.refresh_tokens.clear()
        st = self.manager._runtime[1]
        st.not_before = 0
        self.manager.update_guild(100, make_snapshot(100, {1}, title="Third"))
        await self.manager.wait_idle()
        self.assertEqual(self.manager._records[1].status, mp.STATUS_RECONNECT)

        self.assertTrue(fake_logger.log.called)
        logged = "\n".join(
            " ".join(str(arg) for arg in call.args) + json.dumps(call.kwargs, default=str)
            for call in fake_logger.log.call_args_list
        )
        public = "\n".join(components_text(message["view"]) for message in self.channel.sent)
        self.assertTrue(public, "the reconnect notice fell back to the public channel")
        secrets = set(self.fake.secrets) | {CLIENT_SECRET, KEY} | set(self.fake.sessions)
        self.assertTrue(secrets)
        for secret in secrets:
            self.assertNotIn(secret, logged)
            self.assertNotIn(secret, public)
        for code in (pending.user_code, other_pending.user_code):
            self.assertNotIn(code, public, "authorization codes only appear in private messages")

    def test_redact_hides_token_like_values_but_keeps_ids(self):
        text = mp.redact("token abcdefghijklmnopqrstuvwxyz0123456789 for user 123456789012345678 session aaaaaaaa.bbbbbbbbbb")
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz0123456789", text)
        self.assertNotIn("aaaaaaaa.bbbbbbbbbb", text)
        self.assertIn("123456789012345678", text)


# ========== 與 Music.py 的整合 ==========

def make_member(member_id, *, channel=None, bot=False, deaf=False):
    voice = SimpleNamespace(channel=channel, self_deaf=deaf, deaf=False) if channel is not None else None
    permissions = SimpleNamespace(administrator=False, manage_guild=False, manage_channels=False, move_members=False)
    return SimpleNamespace(id=member_id, bot=bot, voice=voice, guild_permissions=permissions)


def make_track(name, *, length=200_000, requester=None, stream=False):
    return SimpleNamespace(
        title=name,
        author=f"{name} artist",
        uri=f"https://www.youtube.com/watch?v={name}",
        identifier=f"id-{name}",
        track_id=f"encoded-{name}",
        length=length,
        is_seekable=not stream,
        is_stream=stream,
        thumbnail=f"https://i.ytimg.com/vi/{name}/hqdefault.jpg",
        track_type=SimpleNamespace(value="youtube"),
        requester=requester,
    )


class FakePlayer:
    def __init__(self, channel, guild):
        self.channel = channel
        self.guild = guild
        self.current = None
        self.position = 0
        self.volume = 100
        self.is_paused = False
        self.rate = 1.0
        self.node = None
        self.filters = None
        self.play = AsyncMock(side_effect=self._play)
        self.stop = AsyncMock(side_effect=self._stop)
        self.destroy = AsyncMock()
        self.set_pause = AsyncMock(side_effect=self._set_pause)
        self.set_volume = AsyncMock()
        self.seek = AsyncMock()
        self.add_filter = AsyncMock(side_effect=self._add_filter)
        self.reset_filters = AsyncMock()

    @property
    def is_playing(self):
        return self.current is not None

    async def _play(self, track, start=0):
        self.current = track

    async def _stop(self):
        self.current = None

    async def _set_pause(self, value):
        self.is_paused = value

    async def _add_filter(self, new_filter, fast_apply=False):
        self.rate = float(getattr(new_filter, "speed", 1.0) or 1.0)


class MusicIntegrationTests(PresenceBase):
    async def asyncSetUp(self):
        music.sessions.clear()
        music.leave_timers.clear()
        self.voice = SimpleNamespace(id=200, members=[])
        self.guild = SimpleNamespace(id=100, voice_client=None, me=SimpleNamespace(id=BOT_ID))
        self.members = {}
        self.guild.get_member = lambda member_id: self.members.get(member_id)
        self.bot.get_guild = MagicMock(return_value=self.guild)
        self.cog = music.Music(self.bot)
        self.cog._schedule_panel = MagicMock()
        self.cog._refresh_panel_now = AsyncMock()
        presence = self.cog._presence
        presence._db_path = self.db_path
        presence.http.transport = self.fake.transport
        presence._locale_resolver = lambda user_id: "en"
        presence.debounce = 0
        presence.settle_delay = 60
        presence.intro_delay = 0
        self.presence = presence
        self.managers.append(presence)
        self.assertTrue(presence.start())
        self.player = FakePlayer(self.voice, self.guild)
        self.guild.voice_client = self.player
        self.owner = self.join(1)
        self.session = self.cog._create_session(self.guild, owner=self.owner, text_channel=self.channel)

    async def asyncTearDown(self):
        tasks = [task for task in list(self.cog._notification_tasks) if not task.done()]
        tasks += [task for task in music.leave_timers.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        music.leave_timers.clear()
        await super().asyncTearDown()

    def join(self, member_id, **kwargs):
        member = make_member(member_id, channel=self.voice, **kwargs)
        member.guild = self.guild
        self.voice.members.append(member)
        self.members[member_id] = member
        return member

    async def start_track(self, track):
        self.assertTrue(await self.cog._play_track(self.guild, self.player, self.session, track))
        await self.cog._on_lyra_track_start_impl(self.player, track)
        await self.presence.wait_idle()

    def assert_start_near(self, activity, position_ms, rate=1.0):
        expected = time.time() * 1000 - position_ms / rate
        self.assertAlmostEqual(activity["timestamps"]["start"], expected, delta=1500)

    async def test_track_start_pause_resume_seek_and_speed_changes(self):
        self.link(self.presence, 1)
        track = make_track("song")
        await self.start_track(track)
        activity = self.fake.last_activity()
        self.assertEqual((activity["details"], activity["state"]), ("song", "song artist"))
        self.assertEqual(activity["timestamps"]["end"] - activity["timestamps"]["start"], 200_000)
        self.assert_start_near(activity, 0)

        self.assertTrue((await self.cog.op_pause(self.guild, self.owner, True)).ok)
        await self.presence.wait_idle()
        paused = self.fake.last_activity()
        self.assertNotIn("timestamps", paused)
        self.assertEqual(paused["state"], "⏸️ Paused · song artist")

        self.assertTrue((await self.cog.op_pause(self.guild, self.owner, False)).ok)
        await self.presence.wait_idle()
        self.assert_start_near(self.fake.last_activity(), 0)

        self.assertTrue((await self.cog.op_seek(self.guild, self.owner, "1:00")).ok)
        await self.presence.wait_idle()
        self.assert_start_near(self.fake.last_activity(), 60_000)

        self.assertTrue((await self.cog.op_filter(self.guild, self.owner, "nightcore")).ok)
        await self.presence.wait_idle()
        sped_up = self.fake.last_activity()["timestamps"]
        self.assertAlmostEqual(sped_up["end"] - sped_up["start"], 200_000 / 1.2, delta=2)

        # 換歌（被取代）：新的歌從頭開始
        await self.start_track(make_track("next"))
        replaced = self.fake.last_activity()
        self.assertEqual(replaced["details"], "next")
        self.assert_start_near(replaced, 0, rate=1.2)

    async def test_voice_join_leave_deafen_and_undeafen(self):
        self.link(self.presence, 2)
        await self.start_track(make_track("song"))
        self.assertEqual(self.fake.activities(), [], "user 2 is not in the channel yet")

        listener = self.join(2)
        await self.cog._on_voice_state_update_impl(listener, SimpleNamespace(channel=None), SimpleNamespace(channel=self.voice))
        await self.presence.wait_idle()
        self.assertEqual(len(self.fake.activities()), 1)

        listener.voice.self_deaf = True
        await self.cog._on_voice_state_update_impl(listener, SimpleNamespace(channel=self.voice), SimpleNamespace(channel=self.voice))
        await self.presence.wait_idle()
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 1, "deafened users are not listening")

        listener.voice.self_deaf = False
        await self.cog._on_voice_state_update_impl(listener, SimpleNamespace(channel=self.voice), SimpleNamespace(channel=self.voice))
        await self.presence.wait_idle()
        self.assertEqual(len(self.fake.activities()), 2)

        self.voice.members.remove(listener)
        listener.voice = None
        await self.cog._on_voice_state_update_impl(listener, SimpleNamespace(channel=self.voice), SimpleNamespace(channel=None))
        await self.presence.wait_idle()
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 2)

    async def test_listener_joining_an_already_playing_channel_gets_the_intro(self):
        await self.start_track(make_track("song"))
        self.assertEqual(len(self.channel.sent), 1, "the owner got the first prompt when the track started")
        joiner = self.join(3)
        self.presence._intro_cooldown.clear()
        await self.cog._on_voice_state_update_impl(joiner, SimpleNamespace(channel=None), SimpleNamespace(channel=self.voice))
        await self.presence.wait_idle()
        self.assertEqual(len(self.channel.sent), 2)
        text = components_text(self.channel.sent[1]["view"])
        self.assertIn("<@3>", text)
        self.assertNotIn("<@1>", text)

    async def test_slash_command_playback_offers_a_private_intro(self):
        track = make_track("song")
        self.cog._load_tracks = AsyncMock(return_value=([track], None))
        interaction = FakeInteraction(self.owner, guild=self.guild, channel=self.channel)
        await self.cog._run_slash(interaction, lambda ack: self.cog.op_play(self.guild, self.owner, self.channel, "song", ack=ack))
        intro = interaction.followup.send.await_args.kwargs
        self.assertTrue(intro["ephemeral"])
        self.assertIn("music_presence:link", components_text(intro["view"]))

        await self.cog._on_lyra_track_start_impl(self.player, track)
        await self.presence.wait_idle()
        self.assertEqual(self.channel.sent, [], "no public prompt for someone who already saw it privately")

    async def test_single_track_card_separates_emoji_title_from_source_url(self):
        title = "Teto the 31st 🎵 ［歌］ [Live] 🧑‍🎤"
        track = make_track("emoji")
        track.title = title
        track.uri = "https://www.youtube.com/watch?v=uWMr160_Aso"
        for position in (0, 1):
            for thumbnail in (None, "https://i.ytimg.com/vi/uWMr160_Aso/hqdefault.jpg"):
                with self.subTest(position=position, thumbnail=thumbnail):
                    track.thumbnail = thumbnail
                    with music.i18n.use_locale("en"):
                        view = self.cog._build_added_view(self.owner, [track], position=position)
                    children = view.to_components()[0]["components"]
                    card = children[0]
                    texts = [part["content"] for part in card.get("components", [card])]
                    self.assertIn("### Teto the 31st 🎵 ［歌］", "\n".join(texts))
                    self.assertIn("🧑‍🎤", "\n".join(texts))
                    self.assertNotIn(track.uri, "\n".join(texts))
                    button, = children[1]["components"]
                    self.assertEqual(button["style"], discord.ButtonStyle.link.value)
                    self.assertEqual(button["label"], "Open track source")
                    self.assertEqual(button["url"], track.uri)

    async def test_single_track_card_omits_missing_or_invalid_source(self):
        track = make_track("song")
        for uri in (None, "https://[invalid", "file:///track.mp3", "https://example.com/" + "x" * 512):
            with self.subTest(uri=uri):
                track.uri = uri
                with music.i18n.use_locale("en"):
                    view = self.cog._build_added_view(self.owner, [track], position=0)
                children = view.to_components()[0]["components"]
                self.assertEqual(len(children), 1)

    async def test_prefix_command_playback_offers_the_intro_in_the_music_channel(self):
        track = make_track("song")
        self.cog._load_tracks = AsyncMock(return_value=([track], None))
        ctx = SimpleNamespace(guild=self.guild, author=self.owner, channel=self.channel, send=AsyncMock(), typing=AsyncMock())
        await self.cog._run_ctx(ctx, lambda ack: self.cog.op_play(self.guild, self.owner, self.channel, "song", ack=ack))
        await self.cog._on_lyra_track_start_impl(self.player, track)
        await self.presence.wait_idle()
        self.assertEqual(len(self.channel.sent), 1)
        self.assertIn("<@1>", components_text(self.channel.sent[0]["view"]))

    async def test_queue_exhaustion_and_teardown_clear_the_activity(self):
        self.link(self.presence, 1)
        track = make_track("last")
        await self.start_track(track)
        self.player.current = None  # lava_lyra 在 TrackEnd 前清掉 current
        await self.cog._on_lyra_track_end_impl(self.player, track, "finished")
        await self.presence.wait_idle()
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 1)
        self.assertIsNotNone(self.session.idle_deadline, "playback still idles normally")

        await self.start_track(make_track("again"))
        await self.cog._teardown(self.guild.id)
        await self.presence.wait_idle()
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 2)

    async def test_halted_queue_clears_the_activity(self):
        self.link(self.presence, 1)
        await self.start_track(make_track("song"))
        self.player.current = None
        self.session.consecutive_failures = music.MAX_CONSECUTIVE_FAILURES
        self.cog._halt(self.guild, self.session)
        await self.presence.wait_idle()
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 1)

    async def test_radio_metadata_updates_the_activity(self):
        self.link(self.presence, 1)
        self.session.radio_station = "listenmoe"
        stream = make_track("stream", stream=True, length=0)
        await self.start_track(stream)
        started = datetime.fromtimestamp(time.time() - 30, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        self.cog._set_radio_info("listenmoe", {
            "title": "Radio Song",
            "artist": "Radio Artist",
            "display": "Radio Artist - Radio Song",
            "duration": 180_000,
            "start_time": started,
            "url": "https://listen.moe/",
        })
        await asyncio.sleep(0)
        await self.presence.wait_idle()
        activity = self.fake.last_activity()
        self.assertEqual(activity["details"], "Radio Song")
        self.assertEqual(activity["state"], "Radio Artist · 📻 LISTEN.moe")
        self.assertEqual(activity["timestamps"]["end"] - activity["timestamps"]["start"], 180_000)

        self.cog._set_radio_info("listenmoe", {"title": "Next Radio Song", "artist": "Someone", "display": "Someone - Next Radio Song"})
        await asyncio.sleep(0)
        await self.presence.wait_idle()
        self.assertEqual(self.fake.last_activity()["details"], "Next Radio Song")
        self.assertNotIn("timestamps", self.fake.last_activity())

    async def test_bot_moved_to_another_channel_updates_the_listeners(self):
        self.link(self.presence, 1)
        self.link(self.presence, 5)
        await self.start_track(make_track("song"))
        other = SimpleNamespace(id=201, members=[])
        mover = make_member(5, channel=other)
        mover.guild = self.guild
        other.members.append(mover)
        bot_member = SimpleNamespace(id=BOT_ID, bot=True, guild=self.guild)
        await self.cog._on_voice_state_update_impl(bot_member, SimpleNamespace(channel=self.voice), SimpleNamespace(channel=other))
        await self.presence.wait_idle()
        self.assertIn(5, self.presence.guild_snapshot(100).listeners)
        self.assertNotIn(1, self.presence.guild_snapshot(100).listeners)
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 1)

    async def test_presence_requests_only_run_in_background_workers(self):
        for name in ("update_guild", "clear_guild", "note_voice_state", "offer_intro"):
            self.assertFalse(inspect.iscoroutinefunction(getattr(mp.PresenceManager, name)), name)
        self.link(self.presence, 1)
        self.fake.task_probe = asyncio.current_task
        track = make_track("song")
        reply = await self.cog.enqueue_tracks(self.guild, self.owner, self.channel, [track])
        self.assertTrue(reply.ok)
        self.assertEqual(self.fake.requests, [], "nothing is sent while the guild lock is held")
        await self.cog._on_lyra_track_start_impl(self.player, track)
        await self.presence.wait_idle()
        self.player.current = None
        await self.cog._on_lyra_track_end_impl(self.player, track, "finished")
        await self.presence.wait_idle()
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 1)
        self.assertTrue(self.fake.observed_tasks)
        workers = set(self.presence._workers)
        self.assertTrue(all(task in workers for task in self.fake.observed_tasks))

    async def test_presence_failures_never_break_playback(self):
        self.link(self.presence, 1)
        self.fake.queue("/users/@me/headless-sessions", RuntimeError("unexpected"))
        await self.start_track(make_track("song"))
        self.assertIs(self.player.current.title, "song")

        with patch.object(self.presence, "update_guild", side_effect=RuntimeError("boom")):
            reply = await self.cog.op_pause(self.guild, self.owner, True)
            self.assertTrue(reply.ok)
            self.player.current = None
            await self.cog._on_lyra_track_end_impl(self.player, make_track("song"), "finished")
        self.assertTrue(self.player.is_paused)
        self.assertIsNotNone(self.session.idle_deadline)

    async def test_disabled_feature_is_a_no_op(self):
        SETTINGS["music_presence_enabled"] = False
        cog = music.Music(self.bot)
        cog._schedule_panel = MagicMock()
        cog._presence._db_path = self.db_path
        cog._presence.http.transport = self.fake.transport
        self.managers.append(cog._presence)
        self.assertFalse(cog._presence.start())
        self.assertFalse(cog._presence_ready())
        listener = self.join(2)
        await cog._play_track(self.guild, self.player, self.session, make_track("song"))
        await cog._on_lyra_track_start_impl(self.player, self.player.current)
        await cog._on_voice_state_update_impl(listener, SimpleNamespace(channel=None), SimpleNamespace(channel=self.voice))
        await asyncio.sleep(0.02)
        self.assertEqual(self.fake.requests, [])
        self.assertEqual(self.channel.sent, [])

    async def test_global_toggle_rebuilds_live_listeners_even_without_another_music_event(self):
        self.link(self.presence, 1)
        self.presence.note_voice_state(1, self.guild.id, True)
        await self.start_track(make_track("Old"))
        self.assertEqual(self.fake.last_activity()["details"], "Old")
        SETTINGS["music_presence_enabled"] = False
        self.presence._keepalive_tick()
        await self.presence.wait_idle()
        self.assertFalse(self.presence._guilds)
        self.assertFalse(self.presence._voice_home)
        self.assertFalse(self.presence._settle_handles)
        self.assertEqual(len(self.fake.to("/users/@me/headless-sessions/delete")), 1)

        # The old session ends and another starts while sync is disabled.
        music.sessions.pop(self.guild.id)
        other = SimpleNamespace(id=101)
        voice = SimpleNamespace(id=201, members=[])
        user = make_member(1, channel=voice)
        user.guild = other
        voice.members.append(user)
        other.voice_client = FakePlayer(voice, other)
        other.voice_client.current = make_track("New")
        self.bot.get_guild.side_effect = {100: self.guild, 101: other}.get
        self.cog._create_session(other, owner=user)
        self.cog._presence_note_voice(user, user.voice)
        self.cog._presence_sync(other.id)
        self.assertFalse(self.presence._guilds)
        SETTINGS["music_presence_enabled"] = True
        self.presence._keepalive_tick()
        await self.presence.wait_idle()
        self.assertEqual(self.presence._voice_home, {1: other.id})
        self.assertIsNone(self.presence.guild_snapshot(self.guild.id))
        self.assertEqual(self.fake.last_activity()["details"], "New")

    async def test_global_toggle_between_ticks_discards_stale_voice_home(self):
        self.link(self.presence, 1)
        self.presence.note_voice_state(1, 999, True)
        SETTINGS["music_presence_enabled"] = False
        self.cog._presence_sync(self.guild.id)
        self.assertFalse(self.presence._voice_home)
        self.player.current = make_track("Now")
        SETTINGS["music_presence_enabled"] = True
        self.cog._presence_sync(self.guild.id)
        await self.presence.wait_idle()
        self.assertEqual(self.fake.last_activity()["details"], "Now")


if __name__ == "__main__":
    unittest.main()
