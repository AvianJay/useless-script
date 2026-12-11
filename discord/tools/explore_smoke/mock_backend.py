"""Test harness only: the real Explore backend (Flask + Socket.IO) with Discord faked.

Usage: python mock_backend.py <port> <db_path>

It serves the game from the Explore submodule and runs the production request and socket
handlers against a throwaway database. Nothing leaves this machine: the OAuth exchange and
the Discord user/guild lookups are stubbed, and every other outbound request raises.
"""
import asyncio
import os
import sqlite3
import sys
import urllib.parse
from contextlib import closing
from pathlib import Path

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
from flask import jsonify  # noqa: E402
from hypercorn.asyncio import serve  # noqa: E402
from hypercorn.config import Config  # noqa: E402

database.db.db_path = db_path
database.db.init_database()
Explore.init_db()
Explore._metrics = Explore.explore_metrics.MetricsBuffer(lambda: db_path, Explore.EXPLORE_BUILD_ID)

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


Explore.requests.post = _fake_oauth_exchange
Explore.requests.get = _no_network
Explore._verify_discord_user_token = _fake_verify
Explore._fetch_discord_user_guild_ids = lambda token: set()
Explore._fetch_discord_user_guild_ids_result = lambda token: (True, set())

app = Explore.app
app.view_functions["api_status"] = lambda: jsonify({"id": "123456789012345678", "status": "online"})


@app.route("/__test/state")
def _test_state():
    Explore._metrics.flush()
    with closing(sqlite3.connect(db_path, timeout=10)) as conn:
        rows = conn.execute(
            "SELECT metric, dim, bucket, SUM(count) FROM explore_metrics_daily"
            " GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
        ).fetchall()
    with Explore._session_lock:
        sessions = [
            {key: sess.get(key) for key in ("user_id", "guild_id", "platform")}
            for sess in Explore.socket_sessions.values()
        ]
    return jsonify({
        "pid": os.getpid(),
        "build": Explore.EXPLORE_BUILD_ID,
        "tokens": len(Explore.auth_tokens),
        "sessions": sessions,
        "metrics": [list(row) for row in rows],
        "counters": counters,
    })


@app.route("/__test/forget-tokens", methods=["POST"])
def _test_forget_tokens():
    with Explore._auth_lock:
        Explore.auth_tokens.clear()
    return jsonify({"ok": True})


@app.route("/__test/expire-discord-token", methods=["POST"])
def _test_expire_discord_token():
    counters["reject_verify"] = 1
    return jsonify({"ok": True})


@app.route("/__test/returning-player", methods=["POST"])
def _test_returning_player():
    """A player from before story saves existed: one quest done, no save record."""
    Explore.set_user_data(0, 4242, Explore.EXPLORE_SAVE_DATA_KEY, None)
    Explore.set_user_data(0, 4242, Explore.EXPLORE_QUESTS_KEY, ["vill_rat"])
    return jsonify({"ok": True})


_inner = Explore.asgi_app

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
asyncio.run(serve(asgi, config))
