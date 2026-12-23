"""SQLite outbox. One scheduler, with short transactions shared with Flask workers."""
import asyncio
from contextlib import closing, contextmanager
from functools import wraps
import json
import secrets
import sqlite3

from .models import Event, SocialError

WINDOW = 6 * 3600
SCHEMA = """
CREATE TABLE IF NOT EXISTS social_sources (
 id INTEGER PRIMARY KEY, platform TEXT NOT NULL, external_id TEXT NOT NULL,
 name TEXT NOT NULL, handle TEXT NOT NULL, last_ok REAL, next_poll REAL DEFAULT 0,
 failures INTEGER DEFAULT 0, error TEXT, recent TEXT DEFAULT '[]', gap_at REAL,
 token TEXT NOT NULL, lease REAL DEFAULT 0, hook_at REAL DEFAULT 0,
 last_wake REAL DEFAULT 0, UNIQUE(platform, external_id)
);
CREATE TABLE IF NOT EXISTS social_subscriptions (
 id INTEGER PRIMARY KEY AUTOINCREMENT, source_id INTEGER REFERENCES social_sources,
 guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, kinds TEXT NOT NULL,
 role_id INTEGER, template TEXT NOT NULL, creator INTEGER NOT NULL, editor INTEGER NOT NULL,
 enabled_since REAL, reason TEXT, last_sent REAL, revision INTEGER DEFAULT 1,
 UNIQUE(guild_id, channel_id, source_id)
);
CREATE INDEX IF NOT EXISTS social_active ON social_subscriptions(source_id,reason);
CREATE TABLE IF NOT EXISTS social_events (
 id INTEGER PRIMARY KEY, source_id INTEGER REFERENCES social_sources, item_id TEXT NOT NULL,
 kind TEXT NOT NULL, published REAL NOT NULL, url TEXT, title TEXT, thumbnail TEXT,
 state TEXT, check_at REAL DEFAULT 0, UNIQUE(source_id,item_id,kind)
);
CREATE INDEX IF NOT EXISTS social_checks ON social_events(source_id,check_at);
CREATE TABLE IF NOT EXISTS social_deliveries (
 subscription_id INTEGER REFERENCES social_subscriptions ON DELETE CASCADE,
 event_id INTEGER REFERENCES social_events, status TEXT DEFAULT 'pending',
 attempts INTEGER DEFAULT 0, retry_at REAL DEFAULT 0, message_id INTEGER,
 error TEXT, summary INTEGER DEFAULT 0, recovery INTEGER DEFAULT 0,
 PRIMARY KEY(subscription_id,event_id)
);
CREATE INDEX IF NOT EXISTS social_queue ON social_deliveries(status,retry_at);
CREATE TABLE IF NOT EXISTS social_hooks (
 source_id INTEGER REFERENCES social_sources, kind TEXT, remote_id TEXT,
 PRIMARY KEY(source_id,kind)
);
CREATE TABLE IF NOT EXISTS social_receipts (id TEXT PRIMARY KEY, received REAL);
"""

SUBS = """
SELECT s.*, p.platform,p.external_id,p.handle,p.name,p.last_ok,p.error,p.gap_at,
 EXISTS(SELECT 1 FROM social_deliveries d WHERE d.subscription_id=s.id AND d.status='review') AS review
 FROM social_subscriptions s JOIN social_sources p ON s.source_id=p.id
"""


def transaction(fn):
    @wraps(fn)
    async def run(self, *args, **kwargs):
        def worker():
            with self.connection() as db:
                return fn(self, db, *args, **kwargs)
        return await asyncio.to_thread(worker)
    return run


def pause(db, sub_id, reason):
    db.execute("UPDATE social_subscriptions SET reason=?, revision=revision+1 WHERE id=?", (reason, sub_id))
    db.execute("UPDATE social_deliveries SET status='cancelled' WHERE subscription_id=? "
               "AND status IN ('pending','sending')", (sub_id,))


class Store:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db

    @transaction
    def init(self, db):
        db.executescript(SCHEMA)
        db.execute("UPDATE social_deliveries SET recovery=1 WHERE status='pending'")

    @transaction
    def subscriptions(self, db, guild):
        return [dict(r) for r in db.execute(SUBS + " WHERE s.guild_id=? ORDER BY s.id", (guild,))]

    @transaction
    def save(self, db, source, guild, channel, actor, kinds, role, template, now,
             *, sub_id=None, revision=None):
        db.execute("""INSERT INTO social_sources(platform,external_id,name,handle,token)
                   VALUES(?,?,?,?,?) ON CONFLICT(platform,external_id) DO UPDATE
                   SET name=excluded.name, handle=excluded.handle""",
                   (source.platform, source.external_id, source.name, source.handle, secrets.token_urlsafe(24)))
        sid = db.execute("SELECT id FROM social_sources WHERE platform=? AND external_id=?",
                         (source.platform, source.external_id)).fetchone()[0]
        original = db.execute("SELECT * FROM social_subscriptions WHERE id=? AND guild_id=? "
                              "AND source_id=? AND revision=?", (sub_id, guild, sid, revision)).fetchone()
        if sub_id is not None and not original:
            raise SocialError("stale")
        fields = (guild, channel, sid, actor, ",".join(kinds), role, template)
        try:
            if not original:
                sub_id = db.execute("""INSERT INTO social_subscriptions
                    (guild_id,channel_id,source_id,editor,kinds,role_id,template,enabled_since,creator)
                    VALUES(?,?,?,?,?,?,?,?,?)""", (*fields, now, actor)).lastrowid
            else:
                moved = original["channel_id"] != channel
                changed = moved or original["kinds"] != fields[4]
                if changed:
                    db.execute("UPDATE social_deliveries SET status='cancelled' WHERE subscription_id=? "
                               "AND status IN ('pending','sending')", (sub_id,))
                if moved:
                    # Prior messages belong to the old channel. Never edit them at the new destination.
                    db.execute("UPDATE social_deliveries SET status='archived' "
                               "WHERE subscription_id=? AND status='sent'", (sub_id,))
                since = now if changed or original["reason"] else original["enabled_since"]
                db.execute("""UPDATE social_subscriptions SET guild_id=?,channel_id=?,source_id=?,
                    editor=?,kinds=?,role_id=?,template=?,enabled_since=?,reason=NULL,
                    revision=revision+1 WHERE id=?""", (*fields, since, sub_id))
        except sqlite3.IntegrityError:
            raise SocialError("duplicate") from None
        if not original or original["reason"]:
            db.execute("UPDATE social_sources SET hook_at=0 WHERE id=?", (sid,))
        return sub_id

    @transaction
    def disable(self, db, guild, sub_id, revision, reason="manual"):
        sub = db.execute("SELECT source_id FROM social_subscriptions WHERE guild_id=? AND id=? "
                         "AND revision=?", (guild, sub_id, revision)).fetchone()
        if not sub:
            raise SocialError("stale")
        if reason:
            pause(db, sub_id, reason)
        else:
            db.execute("DELETE FROM social_subscriptions WHERE id=?", (sub_id,))
        db.execute("UPDATE social_sources SET hook_at=0 WHERE id=?", (sub[0],))

    @transaction
    def due(self, db, now):
        rows = db.execute("""SELECT p.*, group_concat(s.kinds) AS interests,
            (SELECT min(check_at) FROM social_events WHERE source_id=p.id AND check_at>0) AS video_at
            FROM social_sources p JOIN social_subscriptions s ON p.id=s.source_id AND s.reason IS NULL
            GROUP BY p.id HAVING p.next_poll<=? OR
            (video_at<=? AND p.failures=0 AND interests LIKE '%live%')""", (now, now))
        return [dict(r) for r in rows]

    @transaction
    def candidates(self, db, sid, feed, now):
        tracked = {r["item_id"]: r for r in db.execute(
            "SELECT * FROM social_events WHERE source_id=? AND kind='video' AND check_at>0", (sid,))}
        candidates = {key: Event(key, "video", r["published"], r["url"], r["title"], r["thumbnail"], r["state"])
                      for key, r in tracked.items() if r["check_at"] <= now}
        for event in feed:
            if event.item_id not in tracked:
                known = db.execute("SELECT state FROM social_events WHERE source_id=? AND item_id=? "
                                   "AND kind='video'", (sid, event.item_id)).fetchone()
                if not known or not known[0]:
                    candidates[event.item_id] = event
        return list(candidates.values())

    @transaction
    def failed(self, db, sid, error, retry):
        db.execute("UPDATE social_sources SET failures=failures+1,error=?,next_poll=? WHERE id=?",
                   (error, retry, sid))
        if error == "changed":
            for sub in db.execute("SELECT id FROM social_subscriptions WHERE source_id=? AND reason IS NULL", (sid,)):
                pause(db, sub["id"], error)
            db.execute("UPDATE social_sources SET hook_at=0 WHERE id=?", (sid,))

    @transaction
    def ingest(self, db, sid, events, now, next_poll, feed_ids=None):
        source = db.execute("SELECT * FROM social_sources WHERE id=?", (sid,)).fetchone()
        subs = list(db.execute("SELECT * FROM social_subscriptions WHERE source_id=? AND reason IS NULL", (sid,)))
        previous = json.loads(source["recent"])
        gap = source["gap_at"]
        recovery = bool(source["failures"] or now > source["next_poll"] + 60)
        if feed_ids is not None:
            if previous and feed_ids and not set(previous).intersection(feed_ids):
                gap = now
            previous = feed_ids
        if source["platform"] == "twitch":
            # Helix is authoritative, including when an old offline arrives after a restart.
            current = {e.item_id for e in events}
            for row in db.execute("SELECT * FROM social_events WHERE source_id=? AND kind='live' "
                                  "AND state='live'", (sid,)):
                if row["item_id"] not in current:
                    events = [*events, Event(row["item_id"], "end", now, row["url"], row["title"], state="ended")]
        for event in sorted(events, key=lambda e: e.published):
            values = (sid, event.item_id, event.kind, event.published, event.url,
                      event.title, event.thumbnail, event.state, event.check_at)
            result = db.execute("""INSERT OR IGNORE INTO social_events
                (source_id,item_id,kind,published,url,title,thumbnail,state,check_at)
                VALUES(?,?,?,?,?,?,?,?,?)""", values)
            if not result.rowcount:
                if event.kind == "video":
                    db.execute("UPDATE social_events SET state=?,check_at=?,title=? WHERE source_id=? "
                               "AND item_id=? AND kind='video' AND state!='ended'",
                               (event.state, event.check_at, event.title, sid, event.item_id))
                continue
            if event.kind == "end":
                db.execute("UPDATE social_events SET state='ended',check_at=0 WHERE source_id=? "
                           "AND item_id=? AND kind IN ('live','video')", (sid, event.item_id))
                db.execute("""UPDATE social_deliveries SET status='cancelled' WHERE status='pending'
                           AND event_id IN (SELECT id FROM social_events WHERE source_id=?
                           AND item_id=? AND kind='live')""", (sid, event.item_id))
            if source["last_ok"] is None:
                continue
            for sub in subs:
                kinds = sub["kinds"].split(",")
                if event.kind == "end":
                    if "live" not in kinds:
                        continue
                elif (event.kind not in kinds or event.published <= sub["enabled_since"]
                      or event.published < now - WINDOW):
                    continue
                if event.kind == "video" and event.state in ("scheduled", "live", "ended") and "live" in kinds:
                    continue
                db.execute("INSERT INTO social_deliveries(subscription_id,event_id,recovery) VALUES(?,?,?)",
                           (sub["id"], result.lastrowid, recovery))
        # Preserve a wake-up that arrived while the upstream request was in flight.
        db.execute("""UPDATE social_sources SET last_ok=?, failures=0, error=NULL, gap_at=?, recent=?,
                   next_poll=CASE WHEN last_wake>? THEN next_poll ELSE ? END WHERE id=?""",
                   (now, gap, json.dumps(previous), now, next_poll, sid))

    @transaction
    def queue(self, db, now):
        db.execute("""UPDATE social_deliveries SET status='expired' WHERE status='pending'
                    AND EXISTS(SELECT 1 FROM social_events WHERE id=event_id AND published<? AND kind!='end')""",
                   (now - WINDOW,))
        # Collapse older posts per destination, retaining the newest three in chronological order.
        rows = db.execute("""SELECT d.subscription_id, d.event_id, d.summary FROM social_deliveries d
            JOIN social_events e ON d.event_id=e.id WHERE d.status='pending' AND d.recovery=1 AND e.kind!='end'
            ORDER BY d.subscription_id,e.published DESC,e.id DESC""")
        groups = {}
        for row in rows:
            groups.setdefault(row[0], []).append(row)
        for sub, group in groups.items():
            if len(group) > 3:
                count = sum(row["summary"] or 1 for row in group[3:])
                db.execute("UPDATE social_deliveries SET summary=? WHERE subscription_id=? AND event_id=?",
                           (count, sub, group[3][1]))
                db.executemany("UPDATE social_deliveries SET status='summarized' "
                               "WHERE subscription_id=? AND event_id=?", [(sub, r[1]) for r in group[4:]])
        return [tuple(r) for r in db.execute("""SELECT subscription_id,event_id FROM social_deliveries
                JOIN social_events ON event_id=id WHERE status IN ('pending','sending') AND retry_at<=?
                ORDER BY published,id LIMIT 100""", (now,))]

    @transaction
    def claim(self, db, sub_id, event_id):
        row = db.execute("""SELECT s.*, p.platform,p.name,e.item_id,e.kind,e.published,e.title,
               e.url,e.thumbnail,d.status,d.attempts,d.summary,d.event_id
               FROM social_deliveries d JOIN social_subscriptions s ON s.id=d.subscription_id
               JOIN social_events e ON e.id=d.event_id JOIN social_sources p ON p.id=s.source_id
               WHERE s.id=? AND d.event_id=? AND s.reason IS NULL AND d.status IN ('pending','sending')""",
                         (sub_id, event_id)).fetchone()
        if not row:
            return
        job = dict(row)
        if row["kind"] in ("live", "end"):
            match = db.execute("""SELECT d.message_id FROM social_deliveries d JOIN social_events e
                ON d.event_id=e.id WHERE d.subscription_id=? AND e.item_id=? AND e.kind IN ('video','live')
                AND d.status='sent' AND d.summary=0 ORDER BY e.kind='live' DESC LIMIT 1""",
                               (sub_id, row["item_id"])).fetchone()
            job["edit"] = match[0] if match else None
        db.execute("UPDATE social_deliveries SET status='sending',attempts=attempts+1 "
                   "WHERE subscription_id=? AND event_id=?", (sub_id, event_id))
        return job

    @transaction
    def finish(self, db, job, status, *, now=0, message=None, error=None, retry=0):
        updated = db.execute("""UPDATE social_deliveries SET status=?,message_id=?,error=?,retry_at=?
            WHERE subscription_id=? AND event_id=? AND status='sending'""",
                             (status, message, error, retry, job["id"], job["event_id"]))
        if message and updated.rowcount:
            db.execute("UPDATE social_subscriptions SET last_sent=? WHERE id=?", (now, job["id"]))

    @transaction
    def metrics(self, db):
        return dict(db.execute("SELECT status,count(*) FROM social_deliveries GROUP BY status"))

    @transaction
    def hooks_due(self, db, now):
        rows = db.execute("""SELECT p.*, EXISTS(SELECT 1 FROM social_subscriptions s WHERE
            s.source_id=p.id AND s.reason IS NULL) AS active FROM social_sources p
            WHERE platform IN ('youtube','twitch') AND hook_at<=? AND (active OR lease>0
            OR EXISTS(SELECT 1 FROM social_hooks h WHERE h.source_id=p.id))""", (now,))
        return [dict(r) for r in rows]

    @transaction
    def hook_retry(self, db, sid, at):
        db.execute("UPDATE social_sources SET hook_at=? WHERE id=?", (at, sid))

    @transaction
    def hooks(self, db, sid):
        return dict(db.execute("SELECT kind,remote_id FROM social_hooks WHERE source_id=?", (sid,)))

    @transaction
    def hook(self, db, sid, kind, remote_id):
        if remote_id:
            db.execute("INSERT OR REPLACE INTO social_hooks VALUES (?,?,?)", (sid, kind, remote_id))
        else:
            db.execute("DELETE FROM social_hooks WHERE source_id=? AND kind=?", (sid, kind))
