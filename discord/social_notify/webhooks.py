"""Flask runs these handlers in worker threads. Pushes only wake official API checks."""
import hmac
import time

from flask import abort, request, Response

from .models import timestamp
from .providers.youtube import topic


def wake(db, sid, now, throttle):
    db.execute("""UPDATE social_sources SET next_poll=min(next_poll,?),last_wake=?
               WHERE id=? AND last_wake<=?""", (now, now, sid, now - throttle))


def youtube(db, source, now):
    if request.method == "POST":
        wake(db, source["id"], now, 60)
        return "", 204
    args = request.args
    mode = "subscribe" if source["active"] else "unsubscribe"
    if (args.get("hub.mode") != mode or args.get("hub.topic") != topic(source["external_id"])
            or not args.get("hub.challenge")):
        abort(404)
    lease = 0
    if source["active"]:
        duration = args.get("hub.lease_seconds", type=int)
        if not duration or duration < 1:
            abort(400)
        lease = now + min(duration, 30 * 86400)
    db.execute("UPDATE social_sources SET lease=?,hook_at=? WHERE id=?",
               (lease, now + (lease - now) * 0.8 if lease else 0, source["id"]))
    return Response(args["hub.challenge"], mimetype="text/plain")


def twitch(db, source, now, secret):
    if not secret or request.method != "POST":
        abort(404)
    headers = request.headers
    mid = headers.get("Twitch-Eventsub-Message-Id", "")
    stamp = headers.get("Twitch-Eventsub-Message-Timestamp", "")
    signature = headers.get("Twitch-Eventsub-Message-Signature", "")
    try:
        fresh = abs(now - timestamp(stamp)) <= 600
    except (ValueError, OverflowError, OSError):
        fresh = False
    digest = hmac.digest(secret.encode(), (mid + stamp).encode() + request.get_data(), "sha256")
    if not fresh or not mid or not hmac.compare_digest(signature.encode(), b"sha256=" + digest.hex().encode()):
        abort(403)
    body = request.get_json()
    sub = body["subscription"]
    kind = sub["type"]
    if (kind not in ("stream.online", "stream.offline")
            or sub["condition"].get("broadcaster_user_id") != source["external_id"]):
        abort(403)
    message = headers.get("Twitch-Eventsub-Message-Type")
    if message == "webhook_callback_verification":
        return Response(body["challenge"], mimetype="text/plain")
    if not db.execute("SELECT 1 FROM social_hooks WHERE source_id=? AND kind=? AND remote_id=?",
                      (source["id"], kind, sub["id"])).fetchone():
        abort(403)
    db.execute("DELETE FROM social_receipts WHERE received<?", (now - 1200,))
    if db.execute("INSERT OR IGNORE INTO social_receipts VALUES(?,?)", (mid, now)).rowcount:
        if message == "revocation":
            db.execute("UPDATE social_sources SET hook_at=0 WHERE id=?", (source["id"],))
        elif message == "notification":
            wake(db, source["id"], now, 0)
        else:
            abort(400)
    return "", 204


def register(app, get_service, clock=time.time):
    @app.route("/api/social/<platform>/<int:sid>/<token>", methods=["GET", "POST"])
    def social_hook(platform, sid, token):
        service = get_service()
        if not service or not service.callback or platform not in service.providers:
            abort(404)
        request.max_content_length = 256 * 1024
        if request.method == "POST":
            request.get_data()
        with service.store.connection() as db:
            source = db.execute("""SELECT p.*, EXISTS(SELECT 1 FROM social_subscriptions s
                WHERE s.source_id=p.id AND s.reason IS NULL) AS active FROM social_sources p
                WHERE id=? AND platform=?""", (sid, platform)).fetchone()
            if not source or not hmac.compare_digest(source["token"].encode(), token.encode()):
                abort(404)
            if platform == "youtube":
                return youtube(db, source, clock())
            if platform == "twitch" and source["active"]:
                return twitch(db, source, clock(), service.providers["twitch"].secret)
            abort(404)
