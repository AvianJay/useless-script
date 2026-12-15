"""Test harness only: the real Explore backend (Flask + Socket.IO) with Discord faked.

Usage: python mock_backend.py <port> <db_path>

It serves the game from the Explore submodule and runs the production request and socket
handlers against a throwaway database. Nothing leaves this machine: the OAuth exchange and
the Discord user/guild lookups are stubbed, and every other outbound request raises.
"""
import asyncio
import io
import os
import sqlite3
import struct
import sys
import time
import urllib.parse
import zlib
from collections import Counter
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

DISCORD_DIR = Path(__file__).resolve().parents[2]
port, db_path = int(sys.argv[1]), sys.argv[2]
os.chdir(DISCORD_DIR)
sys.path.insert(0, str(DISCORD_DIR))

import globalenv  # noqa: E402

_modules = list(globalenv.modules)
globalenv.modules[:] = ["Website"]
try:
    import Explore  # noqa: E402
finally:
    globalenv.modules[:] = _modules

import database  # noqa: E402
import discord  # noqa: E402
import socketio as socketio_client  # noqa: E402
from flask import jsonify, request  # noqa: E402
from hypercorn.asyncio import serve  # noqa: E402
from hypercorn.config import Config  # noqa: E402

database.db.db_path = db_path
database.db.init_database()
Explore.init_db()
Explore._metrics = Explore.explore_metrics.MetricsBuffer(lambda: db_path, Explore.EXPLORE_BUILD_ID)
# Seasons follow the server clock: the harness sits on a day with no event, so results do not depend on
# today's date; a scenario moves the clock with /__test/season-time/<seconds>.
SEASON_DEFAULT_TIME = 1780272000.0  # 2026-06-01 00:00 UTC
Explore._season_time = lambda: SEASON_DEFAULT_TIME

FAKE_DISCORD_TOKEN = "fake-discord-access-token"
counters = {"oauth": 0, "verify": 0, "reject_verify": 0}


class _FakeTokenResponse:
    status_code = 200

    def json(self):
        return {"access_token": FAKE_DISCORD_TOKEN}


def _fake_oauth_exchange(url, *args, **kwargs):
    counters["oauth"] += 1
    return _FakeTokenResponse()


def _fake_verify(token):
    counters["verify"] += 1
    if counters["reject_verify"] > 0:  # an expired Discord access token
        counters["reject_verify"] -= 1
        return None
    return {"id": "4242", "username": "smoke"} if FAKE_DISCORD_TOKEN in str(token) else None


def _no_network(*args, **kwargs):
    raise RuntimeError("outbound requests are disabled in the smoke harness")


# --- Fake guilds: the bot is "in" three servers, the smoke user (4242) is in the first one. ---
SMOKE_USER_ID = 4242
GUILD_HOME = 900000000000000001      # member with Manage Server: may enter and edit
GUILD_PUBLIC = 900000000000000002    # not a member, space is public: may enter, may not edit
GUILD_PRIVATE = 900000000000000003   # not a member, space is private: may not enter


def _fake_guild(guild_id, name, members=(), plain_members=()):
    """members get Manage Server (flipped by /__test/set-admin); plain_members are ordinary members."""
    perms = SimpleNamespace(administrator=False, manage_guild=True)  # /__test/set-admin flips this
    admin = SimpleNamespace(guild_permissions=perms, voice=None)  # voice: /__test/music "listening"
    plain = {
        int(user_id): SimpleNamespace(
            id=int(user_id), voice=None,
            guild_permissions=SimpleNamespace(administrator=False, manage_guild=False),
        )
        for user_id in plain_members
    }
    return SimpleNamespace(
        id=guild_id,
        name=name,
        icon=None,
        member_count=3,
        voice_client=None,
        smoke_perms=perms,
        get_member=lambda user_id: admin if int(user_id) in members else plain.get(int(user_id)),
        default_role=SimpleNamespace(id=guild_id, name="@everyone"),  # the status message checks what @everyone sees
        preferred_locale=None,
        get_channel=lambda channel_id: _status_channel if int(channel_id) == STATUS_CHANNEL_ID else None,
        emojis=(),  # the home server gets some below (emoji paintings)
        stickers=(),  # and stickers (sticker posters)
        voice_channels=[],  # the home server gets two below (voice board)
        stage_channels=[],
    )


GUILDS = {
    # 5151 is the second player (PEER_USER_ID below), an ordinary member of the home server
    GUILD_HOME: _fake_guild(GUILD_HOME, "Smoke Home", members=(SMOKE_USER_ID,), plain_members=(5151,)),
    GUILD_PUBLIC: _fake_guild(GUILD_PUBLIC, "Smoke Public"),
    GUILD_PRIVATE: _fake_guild(GUILD_PRIVATE, "Smoke Private"),
}
USER_GUILD_IDS = {str(GUILD_HOME)}


class _FakeBot:
    """The real bot object (never logged in here) with a guild cache."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    @property
    def guilds(self):
        return list(GUILDS.values())

    def get_guild(self, guild_id):
        return GUILDS.get(int(guild_id))

    @property
    def loop(self):
        # 正式環境的網站跑在 bot 的事件迴圈上（Website.py 用 asyncio.create_task 啟動），
        # Flask 執行緒靠 bot.loop 把通知丟回去；這裡就是 smoke 伺服器自己的迴圈。
        return _server_loop

    def get_channel(self, channel_id):
        if int(channel_id) == BRIDGE_CHANNEL_ID:
            return _bridge_channel
        if int(channel_id) == STATUS_CHANNEL_ID:
            return _status_channel
        return self._real.get_channel(channel_id)


# The Discord channel bridged to the home server's chat (off until /__test/bridge/1).
BRIDGE_CHANNEL_ID = 9090
bridge_log = []  # ["send", message_id, content] / ["delete", message_id]


class _FakeBridgeMessage:
    def __init__(self, message_id):
        self.id = message_id

    async def delete(self):
        bridge_log.append(["delete", self.id])


class _FakeBridgeChannel:
    id = BRIDGE_CHANNEL_ID

    @property
    def guild(self):
        return GUILDS[GUILD_HOME]

    def permissions_for(self, member):
        # Every member of the home server can read and post here (the real bot asks Discord).
        return SimpleNamespace(view_channel=True, send_messages=True, read_message_history=True)

    async def send(self, content, **kwargs):
        message_id = 70000 + len(bridge_log)
        bridge_log.append(["send", message_id, content])
        return _FakeBridgeMessage(message_id)

    def get_partial_message(self, message_id):
        return _FakeBridgeMessage(int(message_id))


_bridge_channel = _FakeBridgeChannel()


# The channel that holds the Explore status message (/__test/status-message/post puts it there).
STATUS_CHANNEL_ID = 9292
status_log = []  # ["send" | "edit", message_id, embed dict] / ["delete", message_id]
_status_deleted = set()  # message ids someone deleted in Discord


class _FakeStatusMessage:
    def __init__(self, message_id):
        self.id = message_id

    async def edit(self, embed=None, view=None, **kwargs):
        if self.id in _status_deleted:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
        status_log.append(["edit", self.id, embed.to_dict() if embed else None])

    async def delete(self):
        status_log.append(["delete", self.id])


class _FakeStatusChannel:
    id = STATUS_CHANNEL_ID
    mention = "<#9292>"

    @property
    def guild(self):
        return GUILDS[GUILD_HOME]

    async def send(self, content=None, embed=None, view=None, **kwargs):
        message_id = 80000 + len(status_log)
        status_log.append(["send", message_id, embed.to_dict() if embed else None])
        return _FakeStatusMessage(message_id)

    def get_partial_message(self, message_id):
        return _FakeStatusMessage(int(message_id))


_status_channel = _FakeStatusChannel()


# Yee playing music in a voice channel of the home server (nothing until /__test/music).
music_state = {"state": None, "visible": True}


class _FakeVoiceChannel:
    id = 9191
    name = "Smoke Voice"

    def permissions_for(self, member):
        # /__test/music with "visible": false hides the channel from every member
        return SimpleNamespace(view_channel=music_state["visible"])


_voice_channel = _FakeVoiceChannel()


def _fake_music_state(guild_id):
    if int(guild_id) != GUILD_HOME or not music_state["state"]:
        return None
    return dict(music_state["state"])


Explore._get_music_state = _fake_music_state


# Voice channels of the home server (voice board). "Lounge" is open to every member; "Staff" only
# to members with Manage Server (the smoke user, not the peer). People join and leave with
# /__test/voice/..., which runs the real on_voice_state_update listener.
class _FakeVoiceBoardChannel:
    def __init__(self, channel_id, name, position, staff_only=False):
        self.id, self.name, self.position, self.category = channel_id, name, position, None
        self.staff_only = staff_only
        self.members = []

    def permissions_for(self, member):
        perms = getattr(member, "guild_permissions", None)
        return SimpleNamespace(view_channel=not self.staff_only or bool(getattr(perms, "manage_guild", False)))


VOICE_LOUNGE = _FakeVoiceBoardChannel(9301, "Lounge", 0)
VOICE_STAFF = _FakeVoiceBoardChannel(9302, "Staff", 1, staff_only=True)
GUILDS[GUILD_HOME].voice_channels = [VOICE_LOUNGE, VOICE_STAFF]
_VOICE_CHANNELS = {c.id: c for c in GUILDS[GUILD_HOME].voice_channels}


Explore.bot = _FakeBot(Explore.bot)
# 計時迴圈不用真的跑：情境用 /__test/growth/tick、/__test/music/tick 自己推進
Explore._ensure_background_tasks = lambda: None
for _guild_id, _is_public in ((GUILD_HOME, False), (GUILD_PUBLIC, True), (GUILD_PRIVATE, False)):
    Explore._update_explore_server_config(_guild_id, is_public=_is_public)

Explore.requests.post = _fake_oauth_exchange
Explore.requests.get = _no_network
Explore._verify_discord_user_token = _fake_verify
Explore._fetch_discord_user_guild_ids = lambda token: set(USER_GUILD_IDS)
Explore._fetch_discord_user_guild_ids_result = lambda token: (True, set(USER_GUILD_IDS))

# Discord Activity instances (personal rooms): instance_id -> {"users": [...], "guild_id": ...}.
# Empty by default, so a launch's instance is not confirmed: launches with a guild_id land in that
# server's space as before, and launches without one land in the player's own room.
# A scenario registers an instance with /__test/activity/<instance_id> to have it confirmed.
ACTIVITY_INSTANCES = {}


def _fake_activity_instance(instance_id):
    entry = ACTIVITY_INSTANCES.get(instance_id)
    if entry is None:
        return None
    location = {"kind": "gc" if entry.get("guild_id") else "pc", "channel_id": "1"}
    if entry.get("guild_id"):
        location["guild_id"] = str(entry["guild_id"])
    return {"application_id": "123456789012345678", "instance_id": instance_id, "location": location, "users": list(entry["users"])}


Explore._fetch_activity_instance = _fake_activity_instance

def _solid_png(size, rgb):
    """A tiny solid-colour PNG (the home server's fake icon), built without extra libraries."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(rgb) * size for _ in range(size))
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


HOME_ICON_PNG = _solid_png(32, (88, 101, 242))
GUILDS[GUILD_HOME].icon = SimpleNamespace(key="smoke-icon", url="https://cdn.invalid/icon.png")
icon_state = {"broken": False}  # /__test/icon-broken/1: the icon URL answers 404 (Discord CDN hiccup)


def _fake_guild_icon(guild_id):
    # The real route fetches Discord's CDN; here the home server has a solid blue icon.
    if int(guild_id) != GUILD_HOME or icon_state["broken"]:
        return jsonify({"error": "Guild has no icon"}), 404
    # no-store so /__test/icon-broken/1 takes effect on the next launch (no cached copy in Chrome)
    return HOME_ICON_PNG, 200, {"Content-Type": "image/png", "Cache-Control": "no-store"}


# The home server's custom emojis (emoji paintings). Only the first three can be hung: the real
# rules leave out integration-managed and role-limited emojis.
def _smoke_emoji(emoji_id, name, rgb, **extra):
    fields = {"animated": False, "managed": False, "roles": [], "available": True, **extra}
    return SimpleNamespace(id=emoji_id, name=name, smoke_rgb=rgb, **fields)


GUILDS[GUILD_HOME].emojis = (
    _smoke_emoji(6001, "smoke_red", (220, 40, 40)),
    _smoke_emoji(6002, "smoke_green", (40, 180, 60)),
    _smoke_emoji(6003, "smoke_gold", (230, 190, 30)),
    _smoke_emoji(6004, "smoke_twitch", (140, 70, 220), managed=True),
    _smoke_emoji(6005, "smoke_mods", (0, 0, 0), roles=["mods"]),
)
emoji_fetches = []  # CDN URLs the emoji route would have fetched


# The home server's stickers (sticker posters). Only the first three can be put up: the real rules
# leave out Lottie stickers (the game can't draw them) and ones that are unavailable.
def _smoke_sticker(sticker_id, name, fmt, rgb, available=True):
    return SimpleNamespace(
        id=sticker_id, name=name, format=getattr(discord.StickerFormatType, fmt), available=available, smoke_rgb=rgb,
    )


GUILDS[GUILD_HOME].stickers = (
    _smoke_sticker(7001, "smoke_cat", "png", (255, 140, 0)),
    _smoke_sticker(7002, "smoke_dance", "apng", (0, 150, 230)),
    _smoke_sticker(7003, "smoke_party", "gif", (200, 0, 160)),
    _smoke_sticker(7004, "smoke_vector", "lottie", (0, 0, 0)),
    _smoke_sticker(7005, "smoke_lost", "png", (0, 0, 0), available=False),
)
sticker_fetches = []  # CDN URLs the sticker route would have fetched


def _smoke_sticker_file(sticker):
    """A 320x320 sticker file like Discord's: animated ones have a black second frame."""
    from PIL import Image

    frames = [Image.new("RGBA", (320, 320), sticker.smoke_rgb + (255,)), Image.new("RGBA", (320, 320), (0, 0, 0, 255))]
    out = io.BytesIO()
    fmt = sticker.format.name
    if fmt == "png":
        frames[0].save(out, format="PNG")
    else:
        frames[0].save(out, format="GIF" if fmt == "gif" else "PNG", save_all=True, append_images=frames[1:], duration=100, loop=0)
    return out.getvalue()


def _fake_proxy_image(cache_key, url, *, shrink_to=None):
    # The real helper fetches Discord's CDN. The routes in front of it (which emoji or sticker may be
    # served) are the real ones; here each emoji is a solid square of its own colour, and each
    # sticker a full-size file of its own colour that goes through the real shrinking.
    # no-store: the picker shows every emoji first, and `paintings` then deletes one; a cached copy
    # would hide the 404 (the real route lets browsers keep the image for an hour)
    headers = {"Content-Type": "image/png", "Cache-Control": "no-store"}
    kind, _, raw_id = cache_key.partition(":")
    if kind == "sticker":
        sticker_fetches.append(url)
        sticker = next((s for s in GUILDS[GUILD_HOME].stickers if s.id == int(raw_id)), None)
        body = Explore._shrink_image(_smoke_sticker_file(sticker), shrink_to) if sticker and shrink_to else None
        if body is None:
            return jsonify({"error": "Upstream error"}), 502
        return body, 200, headers
    emoji_fetches.append(url)
    emoji_id = int(raw_id) if kind == "emoji" else None
    emoji = next((e for e in GUILDS[GUILD_HOME].emojis if e.id == emoji_id), None)
    if emoji is None:
        return jsonify({"error": "Upstream error"}), 502
    return _solid_png(64, emoji.smoke_rgb), 200, headers


Explore._proxy_image = _fake_proxy_image


app = Explore.app
app.view_functions["explore_guild_icon"] = _fake_guild_icon
app.view_functions["api_status"] = lambda: jsonify({"id": "123456789012345678", "status": "online"})
if os.environ.get("SMOKE_LEGACY_LOGIN"):
    # A backend from before /api/explore/auth/session existed: the client must fall back.
    app.view_functions["explore_auth_session"] = lambda: (jsonify({"error": "Not Found"}), 404)


@app.route("/__test/state")
def _test_state():
    Explore._metrics.flush()
    with closing(sqlite3.connect(db_path, timeout=10)) as conn:
        rows = conn.execute(
            "SELECT metric, dim, bucket, SUM(count) FROM explore_metrics_daily"
            " GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
        ).fetchall()
    with Explore._presence_lock:
        players = {
            guild_id: {uid: {key: p.get(key) for key in ("x", "y", "direction", "seat", "status")} for uid, p in room.items()}
            for guild_id, room in Explore.space_players.items()
        }
    with closing(sqlite3.connect(db_path, timeout=10)) as conn:
        visits = [
            list(row) for row in conn.execute(
                "SELECT space_key, user_id, name, is_member FROM explore_space_visits ORDER BY space_key, user_id"
            )
        ]
    with closing(sqlite3.connect(db_path, timeout=10)) as conn:
        mascot_pets = [
            list(row) for row in conn.execute(
                "SELECT user_id, name, is_member FROM explore_mascot_pets ORDER BY user_id"
            )
        ]
    with Explore._session_lock:
        sessions = [
            {"sid": sid, **{key: sess.get(key) for key in ("user_id", "guild_id", "platform")}}
            for sid, sess in Explore.socket_sessions.items()
        ]
    return jsonify({
        "pid": os.getpid(),
        "build": Explore.EXPLORE_BUILD_ID,
        "tokens": len(Explore.auth_tokens),
        "sessions": sessions,
        "metrics": [list(row) for row in rows],
        "counters": counters,
        "api_requests": dict(api_requests),
        "tiles": {str(guild_id): Explore.get_space_tiles(guild_id) for guild_id in GUILDS},
        "objects": {str(guild_id): Explore.get_space_objects(guild_id) for guild_id in GUILDS},
        "member_decor": {str(guild_id): Explore.get_explore_server(guild_id)["member_decor"] for guild_id in GUILDS},
        "players": players,
        "notes": {str(guild_id): Explore.get_space_notes(guild_id) for guild_id in GUILDS},
        "bridge": bridge_log,
        "growth": {str(guild_id): Explore.get_space_growth_minutes(guild_id) for guild_id in GUILDS},
        "visits": visits,
        "visits_hidden": Explore.is_visits_hidden(SMOKE_USER_ID),
        "status_log": status_log,
        "status_message": Explore.get_server_config(GUILD_HOME, Explore.STATUS_MESSAGE_CONFIG_KEY, None),
        "emoji_fetches": emoji_fetches,
        "sticker_fetches": sticker_fetches,
        "mascot": Explore.get_space_mascot(GUILD_HOME),
        "mascot_pets": mascot_pets,
        "souvenirs": Explore.get_user_souvenirs(SMOKE_USER_ID),
        # 個人房間：smoke 玩家和第二位玩家的房間
        "homes": {
            room: {"objects": Explore.get_space_objects(room), "notes": Explore.get_space_notes(room)}
            for room in (Explore.home_room_id(SMOKE_USER_ID), Explore.home_room_id(PEER_USER_ID))
        },
    })


@app.route("/__test/activity/<instance_id>", methods=["POST"])
def _test_activity(instance_id):
    """Who Discord says is in an Activity instance. Body: {"users": [...], "guild_id": optional}."""
    body = request.get_json(silent=True) or {}
    ACTIVITY_INSTANCES[instance_id] = {"users": [str(u) for u in body.get("users", [])], "guild_id": body.get("guild_id")}
    return jsonify({"ok": True})


@app.route("/__test/set-admin/<int:value>", methods=["POST"])
def _test_set_admin(value):
    """Give or take the smoke user's Manage Server permission in the home server."""
    GUILDS[GUILD_HOME].smoke_perms.manage_guild = bool(value)
    return jsonify({"ok": True})


# --- A second player: a Socket.IO client inside this process, in the home server's room. ---
PEER_USER_ID = 5151
_peer = {"client": None, "events": []}
_PEER_EVENTS = (
    "joined", "room_state", "user_joined", "user_moved", "user_left",
    "user_seated", "user_stood", "seat_error", "object_placed", "object_moved", "object_removed", "error", "decor_error",
    "note_posted", "note_removed", "note_error", "space_growth", "space_music", "user_status", "space_voice",
    "mascot_petted", "mascot_state", "mascot_error", "souvenir_got",
    "season_greet", "season_greeted", "season_greet_error",
)


@app.route("/__test/peer/start/<int:x>/<int:y>", methods=["POST"])
def _test_peer_start(x, y):
    """
    The second player joins the home server's room, or ?room=<room> (a personal room "u<id>").
    ?instance=<id>: they logged in from that Activity instance and Discord listed them in it.
    """
    _test_peer_stop()
    events = []
    client = socketio_client.Client()
    for name in _PEER_EVENTS:
        client.on(name, (lambda event: lambda data=None: events.append([event, data]))(name))
    room = request.args.get("room") or str(GUILD_HOME)
    instance_id = request.args.get("instance")
    if instance_id:
        Explore.record_activity_member(instance_id, PEER_USER_ID, "peer")
    token = Explore._issue_explore_auth_token(
        PEER_USER_ID, "peer", {str(GUILD_HOME)},
        # Like a real login: join() re-checks membership with this token (the fake Discord answers).
        discord_token="smoke-peer",
        instance_id=instance_id,
    )
    client.connect(
        f"http://127.0.0.1:{port}",
        auth={"token": token, "platform": "desktop"},
        transports=["polling"],
        socketio_path="explore/socket.io",
    )
    client.emit("join", {"guild_id": room, "map_id": 2, "x": x, "y": y, "direction": 8})
    _peer.update(client=client, events=events)
    return jsonify({"ok": True, "user_id": str(PEER_USER_ID)})


@app.route("/__test/peer/place/<item_id>/<int:x>/<int:y>", methods=["POST"])
def _test_peer_place(item_id, x, y):
    _peer["client"].emit("object_place", {"item_id": item_id, "x": x, "y": y})
    return jsonify({"ok": True})


@app.route("/__test/peer/sit/<int:x>/<int:y>", methods=["POST"])
def _test_peer_sit(x, y):
    _peer["client"].emit("seat_take", {"x": x, "y": y})
    return jsonify({"ok": True})


@app.route("/__test/peer/note/<text>", methods=["POST"])
def _test_peer_note(text):
    _peer["client"].emit("note_post", {"text": text})
    return jsonify({"ok": True})


@app.route("/__test/peer/status", methods=["POST"])
def _test_peer_status():
    """The second player's status text. Body: {"preset", "text"}; an empty body clears it."""
    _peer["client"].emit("status_set", request.get_json(silent=True) or {})
    return jsonify({"ok": True})


@app.route("/__test/peer/mascot-pet", methods=["POST"])
def _test_peer_mascot_pet():
    _peer["client"].emit("mascot_pet", {})
    return jsonify({"ok": True})


@app.route("/__test/peer/mascot-settings", methods=["POST"])
def _test_peer_mascot_settings():
    """The second player (not an admin) tries to change the mascot. Body: the settings."""
    _peer["client"].emit("mascot_settings", request.get_json(silent=True) or {})
    return jsonify({"ok": True})


@app.route("/__test/peer/greet/<int:user_id>", methods=["POST"])
def _test_peer_greet(user_id):
    """The second player greets `user_id` (needs a season with greetings and the two standing close)."""
    _peer["client"].emit("season_greet", {"user_id": str(user_id)})
    return jsonify({"ok": True})


@app.route("/__test/peer/events")
def _test_peer_events():
    return jsonify(_peer["events"])


@app.route("/__test/peer/stop", methods=["POST"])
def _test_peer_stop():
    client = _peer.get("client")
    _peer["client"] = None
    if client is not None:
        client.disconnect()
        # The test client stops polling without telling the server, which would only notice at the ping
        # timeout; end the server side the way a closed Activity does, so the room sees them leave.
        with Explore._session_lock:
            sids = [sid for sid, sess in Explore.socket_sessions.items() if str(sess.get("user_id")) == str(PEER_USER_ID)]
        for sid in sids:
            asyncio.run_coroutine_threadsafe(Explore.sio.disconnect(sid), _server_loop).result(10)
    return jsonify({"ok": True})


@app.route("/__test/place-object/<item_id>/<int:x>/<int:y>", methods=["POST"])
def _test_place_object(item_id, x, y):
    """Another member's furniture in the home server. ?emoji=<id> for a painting, ?sticker=<id> for a poster."""
    emoji = Explore.find_painting_emoji(GUILD_HOME, request.args["emoji"]) if request.args.get("emoji") else None
    sticker = Explore.find_painting_sticker(GUILD_HOME, request.args["sticker"]) if request.args.get("sticker") else None
    if sticker:
        sticker = {"id": sticker["id"], "name": sticker["name"]}
    placed = Explore.place_space_object(GUILD_HOME, 777, item_id, x, y, is_admin=True, emoji=emoji, sticker=sticker)
    return jsonify(placed)


@app.route("/__test/emoji/delete/<int:emoji_id>", methods=["POST"])
def _test_delete_emoji(emoji_id):
    """Someone deletes a custom emoji in Discord (paintings that show it keep their frame)."""
    guild = GUILDS[GUILD_HOME]
    guild.emojis = tuple(e for e in guild.emojis if e.id != emoji_id)
    return jsonify({"ok": True})


@app.route("/__test/sticker/delete/<int:sticker_id>", methods=["POST"])
def _test_delete_sticker(sticker_id):
    """Someone deletes a sticker in Discord (posters that show it stay on the wall)."""
    guild = GUILDS[GUILD_HOME]
    guild.stickers = tuple(s for s in guild.stickers if s.id != sticker_id)
    return jsonify({"ok": True})


@app.route("/__test/icon-broken/<int:value>", methods=["POST"])
def _test_icon_broken(value):
    icon_state["broken"] = bool(value)
    return jsonify({"ok": True})


@app.route("/__test/add-note/<int:user_id>/<text>", methods=["POST"])
def _test_add_note(user_id, text):
    """A note another member left earlier (no cooldown, no bridge copy)."""
    return jsonify(Explore.post_space_note(GUILD_HOME, user_id, f"member{user_id}", text))


@app.route("/__test/bridge/<int:value>", methods=["POST"])
def _test_bridge(value):
    """Bridge the home server's chat to the fake Discord channel (or stop bridging)."""
    Explore.set_server_config(GUILD_HOME, Explore.CHAT_CHANNEL_CONFIG_KEY, str(BRIDGE_CHANNEL_ID) if value else None)
    return jsonify({"ok": True})


@app.route("/__test/growth/<int:minutes>", methods=["POST"])
def _test_growth(minutes):
    """Set how long everyone has spent in the home space, in minutes."""
    with Explore.db.get_connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO explore_space_growth (space_key, minutes) VALUES (?, ?)",
            (Explore._space_key(GUILD_HOME), minutes),
        )
        conn.commit()
    return jsonify({"ok": True})


@app.route("/__test/mascot", methods=["POST"])
def _test_mascot():
    """The home space's mascot before the test. Body: {"species", "name", "hidden", "pets_total", "last_pet_hours_ago"}."""
    body = request.get_json(silent=True) or {}
    hours = body.get("last_pet_hours_ago")
    with Explore.db.get_connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO explore_space_mascot (space_key, species, name, hidden, pets_total, last_pet_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                Explore._space_key(GUILD_HOME), body.get("species", "shiba"), body.get("name"),
                1 if body.get("hidden") else 0, int(body.get("pets_total", 0)),
                None if hours is None else time.time() - float(hours) * 3600,
            ),
        )
        conn.commit()
    return jsonify({"ok": True, "mascot": Explore.get_space_mascot(GUILD_HOME)})


@app.route("/__test/pet-elsewhere/<int:guild_id>", methods=["POST"])
def _test_pet_elsewhere(guild_id):
    """The smoke user petted the mascot of another space earlier (souvenirs count different spaces)."""
    return jsonify(Explore.pet_space_mascot(guild_id, SMOKE_USER_ID, "smoke", False))


@app.route("/__test/quests-done/<quest_ids>", methods=["POST"])
def _test_quests_done(quest_ids):
    """The smoke user already finished these quests (e.g. chapter 1 before testing chapter 2)."""
    done = Explore.get_user_completed_quests(SMOKE_USER_ID) | set(quest_ids.split(","))
    Explore.set_user_data(0, SMOKE_USER_ID, Explore.EXPLORE_QUESTS_KEY, sorted(done))
    return jsonify(sorted(Explore.get_user_completed_quests(SMOKE_USER_ID)))


@app.route("/__test/season-time/<int:timestamp>", methods=["POST"])
def _test_season_time(timestamp):
    """Pretend the server's clock is at `timestamp` when it decides the season (0: back to the no-event day)."""
    Explore._season_time = (lambda: float(timestamp)) if timestamp else (lambda: SEASON_DEFAULT_TIME)
    return jsonify({"ok": True, "season": Explore._season_payload(Explore.current_season())})


@app.route("/__test/greeting/<int:user_id>/<int:other_id>", methods=["POST"])
def _test_greeting(user_id, other_id):
    """Record that two people greeted each other in the current season (without anyone on screen)."""
    season = Explore.current_season()
    if not season:
        return jsonify({"ok": False, "error": "no season"}), 409
    is_new, counts = Explore.record_season_greeting(season["id"], user_id, other_id)
    return jsonify({"ok": True, "new": is_new, "counts": counts})


@app.route("/__test/server-config/<int:guild_id>", methods=["POST"])
def _test_server_config(guild_id):
    """Change a fake server's Explore settings. Body: any of {"enabled", "is_public", "require_join"}."""
    body = request.get_json(silent=True) or {}
    changes = {key: bool(body[key]) for key in ("enabled", "is_public", "require_join") if key in body}
    return jsonify({"ok": True, "server": Explore._update_explore_server_config(guild_id, **changes)})


@app.route("/__test/growth/tick", methods=["POST"])
def _test_growth_tick():
    """One minute of the growth timer, run on the server's event loop."""
    asyncio.run_coroutine_threadsafe(Explore._growth_tick(), _server_loop).result(10)
    return jsonify({"ok": True, "growth": Explore.get_space_growth_minutes(GUILD_HOME)})


@app.route("/__test/music", methods=["POST"])
def _test_music():
    """
    What Yee plays in the home server's voice channel. Body: {"title", "author", "paused", "radio",
    "visible", "listening"} — an empty body stops the music; "visible": false hides the channel from
    members; "listening": true puts the smoke user in that voice channel (the in-game player opens).
    """
    body = request.get_json(silent=True) or {}
    music_state["visible"] = bool(body.get("visible", True))
    if body.get("title"):
        music_state["state"] = {
            "title": body["title"],
            "author": body.get("author"),
            "thumbnail": None,
            "url": body.get("url"),
            "current": 12,
            "is_paused": bool(body.get("paused")),
            "is_radio": bool(body.get("radio")),
        }
        GUILDS[GUILD_HOME].voice_client = SimpleNamespace(channel=_voice_channel)
    else:
        music_state["state"] = None
        GUILDS[GUILD_HOME].voice_client = None
    listening = bool(body.get("listening")) and music_state["state"] is not None
    GUILDS[GUILD_HOME].get_member(SMOKE_USER_ID).voice = SimpleNamespace(channel=_voice_channel) if listening else None
    return jsonify({"ok": True})


def _voice_state_changed(member):
    """Like Discord's VOICE_STATE_UPDATE: the real listener resyncs the home server's voice boards."""
    listener = Explore.ExplorerCommands.on_voice_state_update
    asyncio.run_coroutine_threadsafe(listener(None, member, None, None), _server_loop).result(10)


def _voice_person(user_id):
    return next((m for c in _VOICE_CHANNELS.values() for m in c.members if m.id == user_id), None)


@app.route("/__test/voice/join/<int:channel_id>/<int:user_id>/<name>", methods=["POST"])
def _test_voice_join(channel_id, user_id, name):
    """Someone joins a voice channel of the home server (?mute=1, ?deaf=1, ?bot=1)."""
    _test_voice_leave(user_id, notify=False)
    member = SimpleNamespace(
        id=user_id, name=name, display_name=name, bot=request.args.get("bot") == "1", guild=GUILDS[GUILD_HOME],
        voice=SimpleNamespace(self_mute=request.args.get("mute") == "1", mute=False, self_deaf=request.args.get("deaf") == "1", deaf=False),
    )
    _VOICE_CHANNELS[channel_id].members.append(member)
    _voice_state_changed(member)
    return jsonify({"ok": True})


@app.route("/__test/voice/leave/<int:user_id>", methods=["POST"])
def _test_voice_leave(user_id, notify=True):
    member = _voice_person(user_id)
    for channel in _VOICE_CHANNELS.values():
        channel.members = [m for m in channel.members if m.id != user_id]
    if member is not None and notify:
        _voice_state_changed(member)
    return jsonify({"ok": True})


@app.route("/__test/voice/tick", methods=["POST"])
def _test_voice_tick():
    """One round of the voice board's fallback timer (every 30 s on the real server)."""
    asyncio.run_coroutine_threadsafe(Explore._sync_space_voice(), _server_loop).result(10)
    return jsonify({"ok": True})


@app.route("/__test/music/tick", methods=["POST"])
def _test_music_tick():
    """One round of the jukebox timer (every 10 s on the real server), run on the server's event loop."""
    asyncio.run_coroutine_threadsafe(Explore._sync_space_music(), _server_loop).result(10)
    return jsonify({"ok": True})


@app.route("/__test/status-message/post", methods=["POST"])
def _test_status_message_post():
    """What /explore-settings status-channel does: post the status message in the fake channel."""
    ok = asyncio.run_coroutine_threadsafe(
        Explore.post_status_message(GUILDS[GUILD_HOME], _status_channel), _server_loop
    ).result(10)
    return jsonify({"ok": ok})


@app.route("/__test/status-message/tick", methods=["POST"])
def _test_status_message_tick():
    """One round of the status message timer (every 20 s on the real bot), run on the server's event loop."""
    asyncio.run_coroutine_threadsafe(Explore.refresh_status_message(GUILD_HOME), _server_loop).result(10)
    return jsonify({"ok": True})


@app.route("/__test/status-message/delete-in-discord", methods=["POST"])
def _test_status_message_deleted():
    """Someone deletes the status message in Discord; the next edit gets 404."""
    entry = Explore.get_server_config(GUILD_HOME, Explore.STATUS_MESSAGE_CONFIG_KEY, None) or {}
    if entry.get("message_id"):
        _status_deleted.add(int(entry["message_id"]))
    return jsonify({"ok": bool(entry)})


@app.route("/__test/banned-word/<word>", methods=["POST"])
def _test_banned_word(word):
    """A custom banned word for the home server's chat (also filters status text)."""
    Explore.set_server_config(GUILD_HOME, Explore.CHAT_BLOCKLIST_CONFIG_KEY, [word])
    return jsonify({"ok": True})


@app.route("/__test/visit", methods=["POST"])
def _test_visit():
    """An earlier visit to the home space. Body: {"user_id", "name", "member", "hours_ago"}."""
    body = request.get_json(silent=True) or {}
    recorded = Explore.record_space_visit(
        GUILD_HOME, int(body["user_id"]), body.get("name"), bool(body.get("member", True)),
        now=time.time() - float(body.get("hours_ago", 0)) * 3600,
    )
    return jsonify({"ok": recorded})


@app.route("/__test/forget-tokens", methods=["POST"])
def _test_forget_tokens():
    with Explore._auth_lock:
        Explore.auth_tokens.clear()
    return jsonify({"ok": True})


@app.route("/__test/revalidate", methods=["POST"])
def _test_revalidate():
    """The every-minute access check (normally part of the growth loop, which is off here)."""
    asyncio.run_coroutine_threadsafe(Explore._revalidate_space_sockets(), _server_loop).result(10)
    return jsonify({"ok": True})


@app.route("/__test/expire-discord-token", methods=["POST"])
def _test_expire_discord_token():
    counters["reject_verify"] = 1
    return jsonify({"ok": True})


@app.route("/__test/set-locale/<locale>", methods=["POST"])
def _test_set_locale(locale):
    """What `/language` does: the player's personal Yee Bot language ("auto" clears it)."""
    Explore.i18n.set_user_locale(SMOKE_USER_ID, None if locale == "auto" else locale)
    return jsonify({"ok": True, "effective": Explore.i18n.resolve_locale(user_id=SMOKE_USER_ID)})


@app.route("/__test/returning-player", methods=["POST"])
def _test_returning_player():
    """A player from before story saves existed: one quest done, no save record."""
    Explore.set_user_data(0, 4242, Explore.EXPLORE_SAVE_DATA_KEY, None)
    Explore.set_user_data(0, 4242, Explore.EXPLORE_QUESTS_KEY, ["vill_rat"])
    return jsonify({"ok": True})


_inner = Explore.asgi_app
api_requests = Counter()  # "METHOD /api/..." -> count, so scenarios can assert on round trips

# Stands in for the Activity origin (https://<app id>.discordsays.com/) with the root URL
# mapping "/" -> "<backend>/explore". Like Discord's proxy, it follows redirects itself, so
# the browser never sees them and the page stays at /__discord/.
DISCORD_ROOT = "/__discord"
_REDIRECTS = {301, 302, 303, 307, 308}


async def _no_body():
    return {"type": "http.request", "body": b"", "more_body": False}


async def _fetch_inner(scope):
    start, chunks = {}, []

    async def capture(message):
        if message["type"] == "http.response.start":
            start.update(message)
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await _inner(scope, _no_body, capture)
    return start, b"".join(chunks)


async def _discord_proxy(scope, send):
    upstream = "/explore" + scope["path"][len(DISCORD_ROOT):]
    for _ in range(5):
        inner = dict(scope, path=upstream, raw_path=upstream.encode())
        start, body = await _fetch_inner(inner)
        location = dict(start.get("headers", [])).get(b"location")
        if start.get("status") not in _REDIRECTS or not location:
            break
        upstream = urllib.parse.urlsplit(urllib.parse.urljoin(upstream, location.decode())).path
    await send(start)
    await send({"type": "http.response.body", "body": body})


async def asgi(scope, receive, send):
    path = scope.get("path", "")
    if scope["type"] == "http" and path.startswith("/api/"):
        api_requests[f"{scope['method']} {path}"] += 1
    if scope["type"] == "http" and (path == DISCORD_ROOT or path.startswith(DISCORD_ROOT + "/")):
        await _discord_proxy(scope, send)
        return
    # Same as the Discord URL mapping that routes /socket.io to /explore/socket.io.
    if scope["type"] in ("http", "websocket") and path.startswith("/socket.io"):
        scope = dict(scope)
        scope["path"] = "/explore" + scope["path"]
        scope["raw_path"] = scope["path"].encode()
    await _inner(scope, receive, send)


config = Config()
config.bind = [f"127.0.0.1:{port}"]
print(f"HARNESS_READY build={Explore.EXPLORE_BUILD_ID} pid={os.getpid()}", flush=True)
_server_loop = None


async def _main():
    global _server_loop
    _server_loop = asyncio.get_running_loop()
    await serve(asgi, config)


asyncio.run(_main())
