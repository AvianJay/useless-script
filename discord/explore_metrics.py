"""Explore 的匿名彙總量測。

設計約束（擁有者要求：盡可能匿名、最小化）：

- 量測表只有「每日計數」，鍵為 (day, build, metric, dim, bucket)。
  不存使用者 ID、伺服器 ID、IP、訊息內容，也沒有逐筆事件紀錄。
- 為了算出回訪分布，本功能唯一新增的個人資料是「最後活躍日期」
  （user_data 的 ``explore_last_seen_day``，只有日期字串）。
- 數值在寫入前就分桶，原始時間長度不落地。
- 事件計數先累積在記憶體，定期批次寫入；程序異常結束時最多遺失一個批次。
  到訪快照則一次寫入當天所有級距，不累加不同日期或版本的快照。

本模組不匯入 globalenv，可單獨執行以查看報表：

    python explore_metrics.py --db data.db --days 14
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import date, datetime, timedelta, timezone

# 日界線採 UTC+8（使用者以台灣為主），固定偏移、不依賴 tz 資料庫。
_DAY_TZ = timezone(timedelta(hours=8))

LAST_SEEN_DAY_KEY = "explore_last_seen_day"

PLATFORMS = ("desktop", "mobile")
BOOT_PHASES = ("scripts", "engine", "auth", "gate", "ready")
# 登入流程每完成一步的時間點（同樣是距離頁面開始載入的累計毫秒）。auth 是登入流程的終點。
# 前端只會送它那個版本實際有的步驟，見 login_step_buckets。
LOGIN_MARKS = (
    "login_start",     # 開始登入
    "login_status",    # 取得 client id（/api/status）
    "login_sdk",       # Discord SDK 就緒（載入 SDK 與握手）
    "login_code",      # Discord 授權完成，拿到 OAuth code
    "login_exchange",  # 伺服器用 code 換到 Discord token（/api/explore/authenticate）
    "login_rpc",       # Discord 用戶端驗證 token 完成（commands.authenticate）
    "login_token",     # 拿到 Explore 的 auth_token
    "auth",
)
BOOT_MAX_MS = 10 * 60 * 1000

_DURATION_BUCKETS = (
    (30, "lt30s"),
    (120, "30s_2m"),
    (300, "2m_5m"),
    (900, "5m_15m"),
    (3600, "15m_60m"),
)
_BOOT_BUCKETS = (
    (1000, "lt1s"),
    (2000, "1s_2s"),
    (3000, "2s_3s"),
    (5000, "3s_5s"),
    (8000, "5s_8s"),
    (12000, "8s_12s"),
    (20000, "12s_20s"),
    (30000, "20s_30s"),
)


def today_key(now: datetime | None = None) -> str:
    current = now.astimezone(_DAY_TZ) if now is not None else datetime.now(_DAY_TZ)
    return current.strftime("%Y-%m-%d")


def normalize_platform(value) -> str:
    text = str(value or "").strip().lower()
    return text if text in PLATFORMS else "unknown"


def bucket_duration_seconds(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    for limit, name in _DURATION_BUCKETS:
        if seconds < limit:
            return name
    return "60m_plus"


def bucket_boot_ms(ms: float) -> str:
    ms = max(0.0, float(ms))
    for limit, name in _BOOT_BUCKETS:
        if ms < limit:
            return name
    return "30s_plus"


def bucket_return_gap(last_seen_day: str | None, today: str) -> str:
    """把「距離上次活躍幾天」分桶；same_day 代表今天已經算過這位使用者。"""
    if not last_seen_day:
        return "new"
    try:
        gap = (date.fromisoformat(today) - date.fromisoformat(str(last_seen_day))).days
    except ValueError:
        return "new"
    if gap <= 0:
        return "same_day"
    if gap == 1:
        return "d1"
    if gap <= 7:
        return "d2_7"
    if gap <= 30:
        return "d8_30"
    return "d31_plus"


def _parse_ms_values(raw, names) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    result: dict[str, int] = {}
    for name in names:
        value = raw.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if value != value or value < 0 or value > BOOT_MAX_MS:  # NaN 或超出合理範圍
            continue
        result[name] = int(value)
    return result


def parse_boot_values(raw) -> dict[str, int]:
    """驗證客戶端回報的開機時間（距離頁面開始載入的累計毫秒），回傳 phase -> 毫秒。"""
    return _parse_ms_values(raw, BOOT_PHASES)


def parse_login_values(raw) -> dict[str, int]:
    """同 parse_boot_values，但只收 LOGIN_MARKS。"""
    return _parse_ms_values(raw, LOGIN_MARKS)


def parse_boot_phases(raw) -> dict[str, str]:
    """同 parse_boot_values，但回傳 phase -> bucket。"""
    return {phase: bucket_boot_ms(value) for phase, value in parse_boot_values(raw).items()}


def boot_step_buckets(values: dict[str, int]) -> dict[str, str]:
    """相鄰兩個階段之間花的時間，回傳 "<前>_to_<後>" -> bucket。

    累計值會混進「使用者多久才按下開始」這種人為等待；分段之後，
    gate_to_ready（過場與載入）才能在改版前後直接比較。
    """
    result: dict[str, str] = {}
    for prev, phase in zip(BOOT_PHASES, BOOT_PHASES[1:]):
        if prev not in values or phase not in values:
            continue
        delta = values[phase] - values[prev]
        if delta < 0:
            continue
        result[f"{prev}_to_{phase}"] = bucket_boot_ms(delta)
    return result


def _login_step_name(mark: str) -> str:
    return mark[len("login_"):] if mark.startswith("login_") else mark


def login_step_buckets(values: dict[str, int]) -> dict[str, str]:
    """登入流程中，依時間排序後相鄰兩個 mark 之間花的時間，另加 total（login_start → auth）。

    不同版本的登入流程步驟和順序不同（例如合併後的登入沒有 status），
    所以不照固定順序配對，而是照實際發生的時間排序。
    回傳 "<前>_to_<後>" -> bucket，名稱去掉 login_ 前綴，例如 "sdk_to_code"。
    """
    ordered = sorted(values.items(), key=lambda item: (item[1], LOGIN_MARKS.index(item[0])))
    result: dict[str, str] = {}
    for (prev, start), (mark, end) in zip(ordered, ordered[1:]):
        result[f"{_login_step_name(prev)}_to_{_login_step_name(mark)}"] = bucket_boot_ms(end - start)
    if "login_start" in values and "auth" in values and values["auth"] >= values["login_start"]:
        result["total"] = bucket_boot_ms(values["auth"] - values["login_start"])
    return result


def init_metrics_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS explore_metrics_daily (
            day TEXT NOT NULL,
            build TEXT NOT NULL,
            metric TEXT NOT NULL,
            dim TEXT NOT NULL,
            bucket TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (day, build, metric, dim, bucket)
        )
        """
    )


_INSERT_DAILY = """
    INSERT INTO explore_metrics_daily (day, build, metric, dim, bucket, count)
    VALUES (?, ?, ?, ?, ?, ?)
"""


class MetricsBuffer:
    """執行緒安全的計數緩衝；一般事件等 flush 才寫，快照使用呼叫端的交易。"""

    def __init__(self, db_path_getter, build: str, *, flush_interval: float = 30.0):
        self._db_path_getter = db_path_getter
        self._build = str(build or "unknown")[:12]
        self._flush_interval = float(flush_interval)
        self._lock = threading.Lock()
        self._pending: dict[tuple[str, str, str, str], int] = {}
        self._last_flush = time.monotonic()
        self._flushing = False
        # Opaque per-navigation nonces only. Never persisted or exposed in reports.
        self._recent_visits: dict[str, float] = {}

    def remember_visit(self, visit_id) -> bool:
        """Return False on a reconnect to the same visit; older clients have no nonce."""
        if not isinstance(visit_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", visit_id):
            return True
        with self._lock:
            now = time.monotonic()
            while self._recent_visits:
                oldest = next(iter(self._recent_visits))
                if self._recent_visits[oldest] > now:
                    break
                self._recent_visits.pop(oldest)
            first = self._recent_visits.pop(visit_id, None) is None
            if len(self._recent_visits) >= 8192:
                self._recent_visits.pop(next(iter(self._recent_visits)))
            self._recent_visits[visit_id] = now + 900
            return first

    def incr(self, metric: str, dim: str = "", bucket: str = "", amount: int = 1, *,
             day: str | None = None,
             snapshot: tuple[sqlite3.Connection, str] | None = None) -> None:
        amount = int(amount)
        if snapshot is not None:
            # 快照的 0 也有意義：有量到但沒有符合的空間，和當天沒有執行不同。
            conn, day = snapshot
            conn.execute(_INSERT_DAILY, (day, self._build, metric, dim, bucket, amount))
            return
        if amount <= 0:
            return
        key = (day or today_key(), str(metric), str(dim), str(bucket))
        with self._lock:
            self._pending[key] = self._pending.get(key, 0) + amount
            due = (
                not self._flushing
                and time.monotonic() - self._last_flush >= self._flush_interval
            )
            if due:
                self._flushing = True
        if due:
            threading.Thread(target=self._flush_safely, name="explore-metrics-flush", daemon=True).start()

    def _flush_safely(self) -> None:
        try:
            self.flush()
        except Exception:
            pass
        finally:
            with self._lock:
                self._flushing = False

    def flush(self) -> int:
        """把累積的計數寫入資料庫，回傳寫入的鍵數。寫入失敗時計數會放回緩衝。"""
        with self._lock:
            pending, self._pending = self._pending, {}
            self._last_flush = time.monotonic()
        if not pending:
            return 0
        try:
            with closing(sqlite3.connect(self._db_path_getter(), timeout=10)) as conn:
                init_metrics_table(conn)
                conn.executemany(
                    _INSERT_DAILY + """
                    ON CONFLICT(day, build, metric, dim, bucket)
                    DO UPDATE SET count = count + excluded.count
                    """,
                    [
                        (day, self._build, metric, dim, bucket, count)
                        for (day, metric, dim, bucket), count in pending.items()
                    ],
                )
                conn.commit()
        except Exception:
            with self._lock:
                for key, count in pending.items():
                    self._pending[key] = self._pending.get(key, 0) + count
            raise
        return len(pending)


def record_session_start(buffer: MetricsBuffer, platform: str, last_seen_day: str | None, *,
                         day: str | None = None) -> str:
    """Use a single date for both counters, even when the DB worker crosses midnight."""
    today = day or today_key()
    platform = normalize_platform(platform)
    buffer.incr("session_start", platform, "all", day=today)
    buffer.incr("return_gap", platform, bucket_return_gap(last_seen_day, today), day=today)
    return today


def record_session_end(buffer: MetricsBuffer, platform: str, seconds: float) -> None:
    buffer.incr("session_len", normalize_platform(platform), bucket_duration_seconds(seconds))


def record_map_dwell(buffer: MetricsBuffer, map_id, seconds: float) -> None:
    if map_id is None:
        return
    seconds = int(max(0.0, float(seconds)))
    dim = str(map_id)[:16]
    buffer.incr("map_dwell", dim, "visits")
    if seconds > 0:
        buffer.incr("map_dwell", dim, "seconds", seconds)


def record_boot(buffer: MetricsBuffer, platform: str, raw_phases) -> int:
    platform = normalize_platform(platform)
    values = parse_boot_values(raw_phases)
    for phase, value in values.items():
        buffer.incr("boot_ms", f"{platform}:{phase}", bucket_boot_ms(value))
    for step, bucket in boot_step_buckets(values).items():
        buffer.incr("boot_step_ms", f"{platform}:{step}", bucket)
    return len(values)


def record_login(buffer: MetricsBuffer, platform: str, raw_marks) -> int:
    """記錄登入流程各步驟花的時間（login_step_ms），回傳記錄的步驟數。"""
    platform = normalize_platform(platform)
    steps = login_step_buckets(parse_login_values(raw_marks))
    for step, bucket in steps.items():
        buffer.incr("login_step_ms", f"{platform}:{step}", bucket)
    return len(steps)


def record_launch(buffer: MetricsBuffer, platform, from_discord: bool) -> None:
    """入口頁被載入一次。和 session_start、boot_ms 的 ready 比較，就能看出多少人在登入或開機途中離開。"""
    buffer.incr("launch", normalize_platform(platform), "discord" if from_discord else "other")


WEEKLY_RECAP_RESULTS = ("sent", "empty", "late", "disabled", "gone", "failed")


def record_weekly_recap(buffer: MetricsBuffer, result: str) -> None:
    """每週回顧：貼了幾則、幾則因為那週沒什麼而沒貼、錯過、頻道不見等。不記是哪個伺服器。"""
    if result in WEEKLY_RECAP_RESULTS:
        buffer.incr("weekly_recap", result, "all")


STREET_ACTIONS = ("directory", "random", "random_empty", "visit_other")


def record_street(buffer: MetricsBuffer, action: str) -> None:
    """大廳的公開空間目錄：打開幾次、隨機拜訪幾次（沒有可去的空間另外算），以及進到別人空間的次數。"""
    if action in STREET_ACTIONS:
        buffer.incr("street", action, "all")


HOME_ACTIONS = ("landed", "enter_own", "enter_other", "list")


def record_home(buffer: MetricsBuffer, action: str) -> None:
    """個人房間：從私訊等地方開啟時落在個人房間幾次、進自己的／別人的房間幾次、打開房間清單幾次。不記是誰的房間。"""
    if action in HOME_ACTIONS:
        buffer.incr("home", action, "all")


_SEASON_ID_RE = re.compile(r"[a-z0-9_]{1,40}")


def record_season_greet(buffer: MetricsBuffer, season_id: str, first: bool) -> None:
    """季節活動的拜年：每個活動拜了幾次年，其中幾次是兩個人第一次互相拜年。不記是誰、在哪裡。"""
    if _SEASON_ID_RE.fullmatch(str(season_id)):
        buffer.incr("season_greet", str(season_id), "first" if first else "again")


SOUVENIR_ACTIONS = ("got", "placed")
_SOUVENIR_ID_RE = re.compile(r"souvenir_[a-z0-9_]{1,40}")


def record_souvenir(buffer: MetricsBuffer, item_id: str, action: str) -> None:
    """紀念品：每一種有幾個人拿到、擺出來幾次。只記目錄裡的物品 id，不記是誰、在哪個空間。"""
    if action in SOUVENIR_ACTIONS and _SOUVENIR_ID_RE.fullmatch(str(item_id)):
        buffer.incr("souvenir", str(item_id), action)


def record_respects(buffer: MetricsBuffer, first: bool) -> None:
    """大草原墓碑的「按 F 致敬」：按了幾次，其中幾次是第一次按。不記是誰。"""
    buffer.incr("respects", "first" if first else "again", "all")


VISITOR_SNAPSHOT = "space_visitors_7d"


def record_visitor_snapshot(buffer: MetricsBuffer, conn: sqlite3.Connection, now: float, keep_seconds: int) -> str:
    """每個台灣日只取第一次成功的快照，回傳已寫入的日期。僅取人數，不讀出任何識別資料。"""
    day = today_key(datetime.fromtimestamp(now, _DAY_TZ))
    counts = {"1": 0, "2": 0, "3+": 0}
    # 主鍵 (space_key, user_id) 已保證每人每空間一筆；成員與外來訪客都算。
    # 先完成彙總再取得寫鎖，避免掃描到訪表時阻擋其他寫入。
    for (visitors,) in conn.execute(
        """
        SELECT COUNT(*) FROM explore_space_visits
        WHERE space_key GLOB 'guild:[0-9]*' AND last_visit BETWEEN ? AND ?
        GROUP BY space_key
        """,
        (now - keep_seconds, now),
    ):
        counts["3+" if visitors >= 3 else str(visitors)] += 1

    with conn:
        # 判重不含 build：同日更新遊戲或兩個程序同時啟動，也只能留下一份完整快照。
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute(
            "SELECT 1 FROM explore_metrics_daily WHERE day = ? AND metric = ? LIMIT 1",
            (day, VISITOR_SNAPSHOT),
        ).fetchone():
            for bucket, amount in counts.items():
                buffer.incr(VISITOR_SNAPSHOT, "spaces", bucket, amount, snapshot=(conn, day))
    return day


def load_summary(db_path: str, days: int = 14) -> list[tuple[str, str, str, str, str, int]]:
    since = (datetime.now(_DAY_TZ) - timedelta(days=max(1, int(days)) - 1)).strftime("%Y-%m-%d")
    with closing(sqlite3.connect(db_path, timeout=10)) as conn:
        init_metrics_table(conn)
        rows = conn.execute(
            """
            SELECT day, build, metric, dim, bucket, count
            FROM explore_metrics_daily
            WHERE day >= ?
            ORDER BY metric, dim, build, day, bucket
            """,
            (since,),
        ).fetchall()
    return [(str(a), str(b), str(c), str(d), str(e), int(f)) for a, b, c, d, e, f in rows]


def format_summary(rows: list[tuple[str, str, str, str, str, int]]) -> str:
    """事件依 metric / dim / build 加總；重疊的七日快照按日列出，不跨日加總。"""
    if not rows:
        return "(沒有資料)"  # i18n: skip (owner-facing CLI)
    grouped: dict[tuple[str, str, str], dict[str, int]] = {}
    snapshots: dict[str, dict[str, int]] = {}
    for day, build, metric, dim, bucket, count in rows:
        if metric == VISITOR_SNAPSHOT:
            snapshots.setdefault(day, {})[bucket] = count
            continue
        buckets = grouped.setdefault((metric, dim, build), {})
        buckets[bucket] = buckets.get(bucket, 0) + count
    lines = []
    for (metric, dim, build), buckets in sorted(grouped.items()):
        if metric == "map_dwell":
            lines.append(f"{metric} [{dim}] build={build}: visits={buckets.get('visits', 0)}, "
                         f"seconds={buckets.get('seconds', 0)}")
            continue
        total = sum(buckets.values())
        parts = ", ".join(f"{name}={count}" for name, count in sorted(buckets.items()))
        lines.append(f"{metric} [{dim}] build={build} total={total}: {parts}")
    if snapshots:
        # i18n: skip-start (owner-facing CLI)
        lines.append("每日快照（UTC+8）：過去 7 天各空間的不同訪客數，含成員，不跨日加總。")
        lines.append("選擇不列入最近訪客的玩家沒有紀錄，因此數字可能偏低。")
        for day, counts in sorted(snapshots.items()):
            lines.append(f"{day}  3 位以上：{counts['3+']} 間，2 位：{counts['2']} 間，1 位：{counts['1']} 間")
        # i18n: skip-end
    return "\n".join(lines)


def _main() -> None:
    parser = argparse.ArgumentParser(description="Explore 匿名彙總量測報表")  # i18n: skip (owner-facing CLI)
    parser.add_argument("--db", default="data.db", help="SQLite 路徑（預設 data.db）")  # i18n: skip
    parser.add_argument("--days", type=int, default=14, help="回溯天數（預設 14）")  # i18n: skip
    args = parser.parse_args()
    print(format_summary(load_summary(args.db, args.days)))


if __name__ == "__main__":
    _main()
