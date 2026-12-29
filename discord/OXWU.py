# require unoffical oxwu api (https://github.com/AvianJay/useless-script/tree/main/oxwu/)
from globalenv import bot, set_server_config, get_server_config, config, on_close_tasks
import discord
from discord import app_commands
from discord.ext import commands
import aiohttp
import asyncio
import re
import sys
from io import BytesIO
from typing import Optional
from logger import log
import logging
from bs4 import BeautifulSoup
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin
import i18n
from i18n import t

_LOCAL_OXWU_PACKAGE = Path(__file__).resolve().parent.parent / "oxwu"
if str(_LOCAL_OXWU_PACKAGE) not in sys.path:
    sys.path.append(str(_LOCAL_OXWU_PACKAGE))

import uooxwu

TAIWAN_TZ = timezone(timedelta(hours=8))

# 用於關閉時的清理
_oxwu_cog_instance = None

CWA_ORIGIN = "https://www.cwa.gov.tw"
REPORT_HISTORY_LIMIT = 32

# Discord 單一 embed 的上限，超過時整則訊息會被拒收
EMBED_FIELDS_MAX = 25
EMBED_FIELD_VALUE_MAX = 1024
EMBED_TOTAL_MAX = 6000
# 整則訊息另有約 10 KB 的上限（文件沒寫，2026-12 實測），中文一個字佔 3 bytes；
# 這裡留一些空間給自訂文字與圖片網址
EMBED_BYTES_MAX = 8000


def _intensity_rank(label) -> int:
    """震度的排序值，越大越強；看不懂的寫法排在最後。"""
    match = re.match(r"\s*([0-7])\s*([強+]?)", str(label))  # i18n: skip (OXWU API value)
    return int(match[1]) * 2 + bool(match[2]) if match else -1


def _cwa_time_pattern(occurred: datetime) -> re.Pattern:
    """Match an occurrence time to the second, not just the newest list item."""
    # i18n: skip-start (literal date/time separators in CWA reports, not UI text)
    return re.compile(
        rf"(?<!\d)(?:{occurred.year}|{occurred.year - 1911})\s*[-/年]\s*"
        rf"0?{occurred.month}\s*[-/月]\s*0?{occurred.day}(?:\s*日\s*|[T\s]+)"
        rf"0?{occurred.hour}\s*[:時]\s*0?{occurred.minute}\s*[:分]\s*0?{occurred.second}(?!\d)"
    )
    # i18n: skip-end

@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@app_commands.allowed_installs(guilds=True, users=True)
class OXWU(commands.GroupCog, name=app_commands.locale_str("earthquake", i18n_key="cmd.oxwu.earthquake.root.name"), description=app_commands.locale_str("OXWU earthquake monitoring system", i18n_key="cmd.oxwu.earthquake.root.desc")):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.api_url = config("oxwu_api") or "http://127.0.0.1:5000"
        self.api_key = config("oxwu_api_key", "")
        self.temp_channel_id = config("temp_channel_id")
        
        # 共用 aiohttp session（在 on_ready 初始化）
        self._session: Optional[aiohttp.ClientSession] = None
        
        # Socket.IO 客戶端
        self.proxy_client = uooxwu.Client(url=self.api_url, api_key=self.api_key)
        self.town_map = self.proxy_client.load_builtin_town_map()
        self._socket_task: Optional[asyncio.Task] = None
        self._socket_started = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        
        # 儲存最後的警報/報告資訊
        self.last_warning_time: Optional[str] = None
        self.last_report_time: Optional[str] = None
        self._reports_in_flight: set[str] = set()
        # None means fully delivered; a set remembers successful destinations on partial failure.
        self._report_deliveries: dict[str, set[int] | None] = {}
        self._report_media: dict[str, tuple[str, str]] = {}
        
        # 註冊 Socket.IO 事件
        self._register_proxy_events()
        log(
            f"Configured OXWU proxy url={self.api_url} api_key={'set' if bool(self.api_key) else 'missing'}",
            module_name="OXWU",
            level=logging.INFO,
        )
    
    async def _get_session(self) -> aiohttp.ClientSession:
        """取得共用的 aiohttp session"""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6, connect=3))
        return self._session
    
    def _run_on_loop(self, coroutine):
        if self._loop is None:
            return
        asyncio.run_coroutine_threadsafe(coroutine, self._loop)

    def _register_proxy_events(self):
        """註冊 proxy websocket 事件處理器"""
        @self.proxy_client.event()
        def proxy_warning_update(event: uooxwu.WarningUpdateEvent):
            self._run_on_loop(self._handle_warning_changed(event))

        @self.proxy_client.event()
        def proxy_warning_updated(event: uooxwu.WarningUpdatedEvent):
            self._run_on_loop(self._handle_warning_updated(event))
        
        @self.proxy_client.event()
        def proxy_report_update(event: uooxwu.ReportUpdateEvent):
            self._run_on_loop(self._handle_report_changed(event))
        
        @self.proxy_client.event()
        def connect():
            log("Proxy Socket.IO connected", module_name="OXWU", level=logging.INFO)
        
        @self.proxy_client.event()
        def disconnect():
            log("Proxy Socket.IO disconnected", module_name="OXWU", level=logging.WARNING)
    
    async def _handle_warning_changed(self, data):
        """處理速報更新事件"""
        new_time = data.time if hasattr(data, "time") else data.get("time")
        if new_time and new_time != self.last_warning_time:
            self.last_warning_time = new_time
            # print(f"[OXWU] 收到新速報: {new_time}")
            log(f"Received new warning: {new_time}", module_name="OXWU", level=logging.INFO)

            # 上傳截圖
            screenshot_url = await self._upload_screenshot_to_temp("warning")
            
            # 取得詳細資訊
            info = self._build_warning_info_from_event(data)
            if info is not None:
                fetched_info = await self._fetch_warning_info()
                info = self._merge_warning_info(info, fetched_info)
            else:
                info = await self._fetch_warning_info()
            if info:
                await self._send_to_all_servers(lambda: self._create_warning_embed(info, screenshot_url), "oxwu_warning_channel")
    
    async def _handle_warning_updated(self, data):
        info = self._build_warning_info_from_event(data)
        if info is not None:
            fetched_info = await self._fetch_warning_info()
            info = self._merge_warning_info(info, fetched_info)
        else:
            info = await self._fetch_warning_info()

        if info:
            estimated_count = len(info.get("estimated_intensities") or {})
            arrival_count = len(info.get("arrival_times") or {})
            log(
                f"Warning update data synced: arrival_times={arrival_count}, estimated_intensities={estimated_count}",
                module_name="OXWU",
                level=logging.INFO,
            )

    async def _handle_report_changed(self, data):
        """Process each occurrence once, even if a newer earthquake arrives during retries."""
        new_time = data.time if hasattr(data, "time") else data.get("time")
        if not new_time or new_time in self._reports_in_flight:
            return
        if new_time in self._report_deliveries and self._report_deliveries[new_time] is None:
            return

        self._reports_in_flight.add(new_time)
        try:
            # The event can carry the original report, while the proxy's GET
            # endpoint always returns the latest one (possibly stale or newer).
            raw = data if isinstance(data, dict) else getattr(data, "raw", {})
            attached = raw.get("data") or {}
            report = attached.get("report") if attached.get("ok") else None
            if not report or report.get("time") != new_time:
                for attempt in range(3):
                    if attempt:
                        await asyncio.sleep(2)
                    report = await self._fetch_report_info()
                    if report and report.get("time") == new_time:
                        break
                else:
                    log(f"No matching details for report {new_time}; left retryable",
                        module_name="OXWU", level=logging.WARNING)
                    return

            screenshot = await self._report_screenshot(new_time)
            link, image = await self._fetch_cwa_media(new_time)
            build_view = (lambda: self._build_cwa_report_link_view(link)) if link else None
            delivered = self._report_deliveries.setdefault(new_time, set())
            for attempt in range(2):
                if attempt:
                    await asyncio.sleep(2)
                if await self._send_to_all_servers(
                    lambda: self._create_report_embed(report, screenshot, image),
                    "oxwu_report_channel",
                    build_view=build_view,
                    delivered=delivered,
                ):
                    self._report_deliveries[new_time] = None
                    self.last_report_time = max(new_time, self.last_report_time or "")
                    break
        except Exception as error:
            log(f"Report processing failed ({type(error).__name__})", module_name="OXWU", level=logging.ERROR)
        finally:
            self._reports_in_flight.discard(new_time)
            if len(self._report_deliveries) > REPORT_HISTORY_LIMIT:
                oldest = next(key for key in self._report_deliveries if key not in self._reports_in_flight)
                self._report_deliveries.pop(oldest)

    async def _report_screenshot(self, report_time: str) -> Optional[str]:
        """Never attach a proxy screenshot if its current report has changed."""
        try:
            screenshot = await self._upload_screenshot_to_temp("report")
            if screenshot:
                current = await self._fetch_report_info()
                if current and current.get("time") == report_time:
                    return screenshot
        except Exception as error:
            log(f"Report screenshot unavailable ({type(error).__name__})", module_name="OXWU", level=logging.WARNING)
        return None

    async def _cwa_page(self, url: str) -> BeautifulSoup:
        session = await self._get_session()
        async with session.get(url) as response:
            response.raise_for_status()
            return BeautifulSoup(await response.text(), "html.parser")

    async def _lookup_cwa_media(self, occurred: datetime) -> tuple[str, str] | None:
        pattern = _cwa_time_pattern(occurred)
        listing = await self._cwa_page(f"{CWA_ORIGIN}/V8/C/E/MOD/EQ_ROW.html?T={int(datetime.now().timestamp())}")
        rows = listing.select("tr.eq-row")
        if not rows:
            return None
        match = next((row for row in rows if pattern.search(row.get_text(" ", strip=True))), None)
        anchor = (match or rows[0]).select_one("a[href]")
        if not anchor:
            return None
        link = urljoin(CWA_ORIGIN, anchor["href"])
        if not link.startswith(CWA_ORIGIN + "/"):
            return None
        detail = await self._cwa_page(link)
        # Some list layouts omit seconds; in that case require a full timestamp
        # on the detail page before accepting the latest link.
        if match is None and not pattern.search(detail.get_text(" ", strip=True)):
            return None
        meta = detail.find("meta", property="og:image")
        if not meta or not meta.get("content"):
            return None
        return link, urljoin(link, meta["content"])

    async def _fetch_cwa_media(self, report_time: str | None, *, attempts: int = 6) -> tuple[str | None, str | None]:
        """Publish a complete (link, image) pair only for this report; never cache misses."""
        if not report_time:
            return None, None
        if report_time in self._report_media:
            return self._report_media[report_time]
        try:
            occurred = datetime.strptime(report_time, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return None, None
        for attempt in range(attempts):
            if attempt:
                await asyncio.sleep(10)
            if report_time in self._report_media:
                return self._report_media[report_time]
            try:
                media = await self._lookup_cwa_media(occurred)
            except Exception as error:
                log(f"CWA media unavailable ({type(error).__name__})", module_name="OXWU", level=logging.WARNING)
                continue
            if media:
                self._report_media[report_time] = media
                if len(self._report_media) > REPORT_HISTORY_LIMIT:
                    self._report_media.pop(next(iter(self._report_media)))
                return media
        return None, None
    
    async def _fetch_screenshot(self, type_: str) -> Optional[bytes]:
        """從 proxy API 取得截圖"""
        try:
            return await asyncio.to_thread(self.proxy_client.get_screenshot, type_)
        except Exception as e:
            log(f"Failed to get screenshot: {e}", module_name="OXWU", level=logging.ERROR)
        return None
    
    async def _upload_screenshot_to_temp(self, type_: str) -> Optional[str]:
        """上傳截圖到臨時頻道並返回 URL"""
        channel_id = config("temp_channel_id")
        if not channel_id:
            log("Temp channel ID not configured; cannot upload screenshot", module_name="OXWU", level=logging.WARNING)
            return None
        
        screenshot = await self._fetch_screenshot(type_)
        if not screenshot:
            log("Failed to get screenshot; cannot upload", module_name="OXWU", level=logging.WARNING)
            return None
        
        channel = self.bot.get_channel(int(channel_id))
        if not channel:
            log("Temp channel not found; cannot upload screenshot", module_name="OXWU", level=logging.WARNING)
            return None
        
        try:
            file = discord.File(BytesIO(screenshot), filename="oxwu_screenshot.png")
            msg = await channel.send(file=file)
            if msg.attachments:
                return msg.attachments[0].url
        except Exception as e:
            log(f"Failed to upload screenshot: {e}", module_name="OXWU", level=logging.ERROR)
        return None
    
    async def _fetch_warning_info(self) -> Optional[dict]:
        """取得地震速報資訊"""
        try:
            warning = await asyncio.to_thread(self.proxy_client.get_warning)
            if warning.ok:
                return warning.raw
        except Exception as e:
            log(f"Failed to get warning info: {e}", module_name="OXWU", level=logging.ERROR)
        return None
    
    async def _fetch_report_info(self) -> Optional[dict]:
        """取得地震報告資訊"""
        try:
            report = await asyncio.to_thread(self.proxy_client.get_report)
            if report.ok:
                return report.raw.get("report")
        except Exception as e:
            log(f"Failed to get report info: {e}", module_name="OXWU", level=logging.ERROR)
        return None
    
    def _build_warning_info_from_event(self, data) -> Optional[dict]:
        warning = getattr(data, "warning", None)
        if warning is not None:
            info = dict(warning.raw or {})
        elif isinstance(data, dict):
            info = dict(data.get("data") or {})
        else:
            info = {}

        if not info:
            return None

        event_arrival_times = getattr(data, "arrival_times", None)
        event_estimated_intensities = getattr(data, "estimated_intensities", None)
        event_arrival_count = getattr(data, "arrival_count", None)
        event_arrival_generated_at = getattr(data, "arrival_generated_at", None)

        if isinstance(data, dict):
            if event_arrival_times is None:
                event_arrival_times = data.get("arrival_times")
            if event_estimated_intensities is None:
                event_estimated_intensities = data.get("estimated_intensities")
            if event_arrival_count is None:
                event_arrival_count = data.get("arrival_count")
            if event_arrival_generated_at is None:
                event_arrival_generated_at = data.get("arrival_generated_at")

        if event_arrival_times is not None:
            info["arrival_times"] = {str(k): int(v) for k, v in event_arrival_times.items()}
        elif warning is not None:
            info["arrival_times"] = {str(k): int(v) for k, v in warning.arrival_times.items()}

        if event_estimated_intensities is not None:
            info["estimated_intensities"] = {
                str(k): str(v) for k, v in event_estimated_intensities.items()
            }
        elif warning is not None:
            info["estimated_intensities"] = {
                str(k): str(v) for k, v in warning.estimated_intensities.items()
            }

        if event_arrival_count is not None:
            info["arrival_count"] = int(event_arrival_count or 0)
        elif warning is not None:
            info["arrival_count"] = int(warning.arrival_count or 0)

        if event_arrival_generated_at is not None:
            info["arrival_generated_at"] = event_arrival_generated_at
        elif warning is not None and warning.arrival_generated_at:
            info["arrival_generated_at"] = warning.arrival_generated_at

        return info

    def _merge_warning_info(self, event_info: Optional[dict], fetched_info: Optional[dict]) -> Optional[dict]:
        if event_info is None:
            return fetched_info
        if fetched_info is None:
            return event_info

        merged = dict(fetched_info)
        merged.update(event_info)

        if event_info.get("arrival_times"):
            merged["arrival_times"] = dict(event_info["arrival_times"])
        elif fetched_info.get("arrival_times"):
            merged["arrival_times"] = dict(fetched_info["arrival_times"])

        if event_info.get("estimated_intensities"):
            merged["estimated_intensities"] = dict(event_info["estimated_intensities"])
        elif fetched_info.get("estimated_intensities"):
            merged["estimated_intensities"] = dict(fetched_info["estimated_intensities"])

        if event_info.get("arrival_count") is not None:
            merged["arrival_count"] = event_info["arrival_count"]
        elif fetched_info.get("arrival_count") is not None:
            merged["arrival_count"] = fetched_info["arrival_count"]

        if event_info.get("arrival_generated_at"):
            merged["arrival_generated_at"] = event_info["arrival_generated_at"]
        elif fetched_info.get("arrival_generated_at"):
            merged["arrival_generated_at"] = fetched_info["arrival_generated_at"]

        return merged

    async def _goto_warning(self):
        """Proxy 模式不需要手動切頁。"""
        return None
    
    async def _goto_report(self):
        """Proxy 模式不需要手動切頁。"""
        return None

    def _build_arrival_lines(self, info: dict, limit: int = 10) -> Optional[str]:
        time_text = info.get("time")
        arrival_times = info.get("arrival_times") or {}
        estimated_intensities = info.get("estimated_intensities") or {}
        if not time_text or not estimated_intensities:
            return None

        try:
            base_time = datetime.strptime(time_text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TAIWAN_TZ)
        except ValueError:
            return None

        county_summary = {}
        for town_id, intensity in estimated_intensities.items():
            town = self.town_map.get(str(town_id))
            town_name = town.name if town else str(town_id)
            county_name = town_name.split(" ", 1)[0]
            rank = _intensity_rank(intensity)
            eta_seconds = arrival_times.get(str(town_id))

            current = county_summary.get(county_name)
            if current is None:
                county_summary[county_name] = {
                    "intensity": intensity,
                    "rank": rank,
                    "eta_seconds": eta_seconds,
                }
                continue

            current_eta = current["eta_seconds"]
            should_replace = rank > current["rank"]
            if not should_replace and rank == current["rank"]:
                if eta_seconds is not None and (current_eta is None or eta_seconds < current_eta):
                    should_replace = True

            if should_replace:
                county_summary[county_name] = {
                    "intensity": intensity,
                    "rank": rank,
                    "eta_seconds": eta_seconds,
                }

        sorted_items = sorted(
            county_summary.items(),
            key=lambda item: (
                -item[1]["rank"],
                item[1]["eta_seconds"] if item[1]["eta_seconds"] is not None else 10**9,
                item[0],
            ),
        )

        lines = []
        for county_name, summary in sorted_items[:limit]:
            eta_seconds = summary["eta_seconds"]
            intensity = summary["intensity"]
            if eta_seconds is not None:
                arrival_dt = base_time + timedelta(seconds=int(eta_seconds))
                arrival_ts = int(arrival_dt.timestamp())
                lines.append(t("oxwu.value.arrival_line_eta", county=county_name, ts=arrival_ts, intensity=intensity))
            else:
                lines.append(t("oxwu.value.arrival_line_arrived", county=county_name, intensity=intensity))

        remaining = len(sorted_items) - limit
        if remaining > 0:
            lines.append(t("oxwu.value.more_regions", count=remaining))
        return "\n".join(lines)

    def _create_warning_embed(self, info: dict, screenshot_url: Optional[str] = None) -> discord.Embed:
        """建立速報 Embed"""
        embed = discord.Embed(
            title=t("oxwu.embed.warning_title"),
            color=discord.Color.red(),
            timestamp=discord.utils.utcnow()
        )
        
        if info.get("time"):
            embed.add_field(name=t("oxwu.field.occurred_at"), value=info["time"], inline=False)
        
        if info.get("location"):
            loc = info["location"]
            embed.add_field(name=t("oxwu.field.epicenter"), value=loc.get("text", t("oxwu.value.unknown")), inline=False)
        
        if info.get("depth"):
            embed.add_field(name=t("oxwu.field.depth"), value=f"{info['depth']} km", inline=True)
        
        if info.get("magnitude"):
            embed.add_field(name=t("oxwu.field.magnitude"), value=f"M {info['magnitude']}", inline=True)
        
        if info.get("maxIntensity"):
            embed.add_field(name=t("oxwu.field.max_intensity"), value=info["maxIntensity"], inline=True)
        
        arrival_lines = self._build_arrival_lines(info)
        if arrival_lines:
            embed.add_field(name=t("oxwu.field.arrival_by_area"), value=arrival_lines, inline=False)

        if screenshot_url:
            embed.set_image(url=screenshot_url)
        
        # embed.set_footer(text="資料來源：OXWU")  # ahh
        return embed
    
    def _create_report_embed(self, report: dict, screenshot_url: Optional[str] = None, cwa_image_url: Optional[str] = None) -> discord.Embed:
        """建立報告 Embed"""
        embed = discord.Embed(
            title=t("oxwu.embed.report_title"),
            color=discord.Color.orange(),
            timestamp=discord.utils.utcnow()
        )
        
        if report.get("number"):
            embed.add_field(name=t("oxwu.field.report_number"), value=report["number"], inline=True)
        
        if report.get("time"):
            embed.add_field(name=t("oxwu.field.occurred_at"), value=report["time"], inline=False)
        
        if report.get("latitude") and report.get("longitude"):
            embed.add_field(
                name=t("oxwu.field.epicenter"),
                value=t("oxwu.value.lat_lon", lat=report['latitude'], lon=report['longitude']),
                inline=False
            )
        
        if report.get("depth"):
            embed.add_field(name=t("oxwu.field.depth"), value=f"{report['depth']} km", inline=True)
        
        if report.get("magnitude"):
            embed.add_field(name=t("oxwu.field.magnitude"), value=f"M {report['magnitude']}", inline=True)
        
        if report.get("maxIntensity"):
            embed.add_field(name=t("oxwu.field.max_intensity"), value=report["maxIntensity"], inline=True)
        
        # 優先使用 CWA 圖片，否則使用截圖
        if cwa_image_url:
            embed.set_image(url=cwa_image_url)
        elif screenshot_url:
            embed.set_image(url=screenshot_url)
        
        embed.set_footer(text=t("oxwu.embed.report_footer"))
        # 最後才加各地震度，才知道 embed 還剩多少空間
        self._add_area_fields(embed, report.get("intensities") or [])
        return embed

    def _add_area_fields(self, embed: discord.Embed, areas: list[dict]):
        """每個地區一欄；大地震的地區太多放不下時，震度小的合併到最後一欄。"""
        def build_field(area):
            stations_texts = []
            for station in area["stations"]:
                names = t("common.list.sep").join(station["names"])
                stations_texts.append(t("oxwu.value.station_level_line", level=station["level"], names=names))
            stations_info = "\n".join(stations_texts)
            if len(stations_info) > EMBED_FIELD_VALUE_MAX:
                stations_info = stations_info[:EMBED_FIELD_VALUE_MAX - 3] + "..."
            return t("oxwu.value.area_field_name", area=area["area"], max_intensity=area["maxIntensity"]), stations_info

        def fits(fields):
            text = "".join(name + value for name, value in fields)
            return (len(embed.fields) + len(fields) <= EMBED_FIELDS_MAX
                    and len(embed) + len(text) <= EMBED_TOTAL_MAX
                    and len(text.encode()) <= EMBED_BYTES_MAX)

        fields = [build_field(area) for area in areas]
        if not fits(fields):
            ranked = [build_field(area) for area in sorted(areas, key=lambda area: -_intensity_rank(area["maxIntensity"]))]
            shown = len(ranked)
            while shown and not fits(fields):
                shown -= 1
                rest = ranked[shown:]
                fields = ranked[:shown] + [(
                    t("oxwu.value.more_regions", count=len(rest)),
                    "\n".join(name for name, _ in rest)[:EMBED_FIELD_VALUE_MAX],
                )]
        for name, value in fields:
            embed.add_field(name=name, value=value, inline=False)

    def _build_cwa_report_link_view(self, cached_link: str) -> discord.ui.View:
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label=t("oxwu.value.cwa_report_btn"), emoji="🌐", url=cached_link, style=discord.ButtonStyle.link))
        return view

    async def _send_to_all_servers(
        self, build_embed, config_key: str, build_view=None, *, delivered: set[int] | None = None,
    ) -> bool:
        """發送訊息到所有已設定的伺服器（含 429 避免機制）。
        build_embed/build_view 是零參數 callable，在每個伺服器的語言 scope 內重新建立，
        確保每個伺服器收到符合自己語言設定的內容。"""
        tasks = []
        failed_count = 0
        for guild in self.bot.guilds:
            if delivered is not None and guild.id in delivered:
                continue
            try:
                channel_id = get_server_config(guild.id, config_key)
                if not channel_id:
                    continue
                channel = self.bot.get_channel(int(channel_id))
                if channel is None:
                    failed_count += 1
                    continue
                text_to_add = get_server_config(guild.id, f"{config_key}_text", "")
                tasks.append((guild.id, guild.name, channel, text_to_add))
            except Exception as error:
                failed_count += 1
                log(f"Invalid notification destination for {guild.id} ({type(error).__name__})",
                    module_name="OXWU", level=logging.WARNING)

        success_count = 0

        # 批次發送，每批 5 個，間隔 0.5 秒
        batch_size = 5
        for i in range(0, len(tasks), batch_size):
            batch = tasks[i:i + batch_size]
            for guild_id, guild_name, channel, text_to_add in batch:
                async with i18n.guild_scope(guild_id):
                    embed = build_embed()
                    view = build_view() if build_view else None
                if await self._send_with_retry(channel, embed, guild_name, text_to_add, view=view):
                    success_count += 1
                    if delivered is not None:
                        delivered.add(guild_id)
                else:
                    failed_count += 1
            # 批次間延遲
            if i + batch_size < len(tasks):
                await asyncio.sleep(0.5)
        log(f"Message send complete: {success_count} succeeded, {failed_count} failed", module_name="OXWU", level=logging.INFO)
        return failed_count == 0
    
    async def _send_with_retry(self, channel, embed: discord.Embed, guild_name: str, text_to_add: str = "", view: Optional[discord.ui.View] = None, max_retries: int = 3):
        """發送訊息並在遇到 429 時重試"""
        for attempt in range(max_retries):
            try:
                await channel.send(content=text_to_add, embed=embed, view=view)
                return True
            except discord.HTTPException as e:
                if e.status == 429:
                    # 從 header 取得重試時間，或預設等待
                    retry_after = getattr(e, 'retry_after', 5)
                    # print(f"[OXWU] 429 限速中，{retry_after:.1f} 秒後重試 ({guild_name})")
                    log(f"Rate limited (429), retrying in {retry_after:.1f}s ({guild_name})", module_name="OXWU", level=logging.WARNING)
                    await asyncio.sleep(retry_after)
                else:
                    # print(f"[OXWU] 無法發送到 {guild_name}: {e}")
                    log(f"Failed to send to {guild_name}: {e}", module_name="OXWU", level=logging.ERROR)
                    return False
            except Exception as e:
                # print(f"[OXWU] 無法發送到 {guild_name}: {e}")
                log(f"Failed to send to {guild_name}: {e}", module_name="OXWU", level=logging.ERROR)
                return False
        # print(f"[OXWU] 重試次數已達上限，放棄發送到 {guild_name}")
        log(f"Max retries reached; giving up sending to {guild_name}", module_name="OXWU", level=logging.ERROR)
        return False
    
    async def _connect_socketio(self):
        """連接到 proxy Socket.IO 伺服器"""
        while not self.bot.is_closed():
            try:
                await asyncio.to_thread(self.proxy_client.connect, wait=True)
            except asyncio.CancelledError:
                break
            except Exception as e:
                log(
                    f"Proxy Socket.IO connection failed ({self.api_url}): {type(e).__name__}: {e}",
                    module_name="OXWU",
                    level=logging.ERROR,
                )
                await asyncio.sleep(10)
    
    @commands.Cog.listener()
    async def on_ready(self):
        """Bot 準備就緒時啟動 Socket.IO 連線；CWA 圖片依報告時間按需取得。"""
        if not self._socket_started:
            self._socket_started = True
            self._loop = asyncio.get_running_loop()
            self._socket_task = self.bot.loop.create_task(self._connect_socketio())
    
    async def cog_unload(self):
        """Cog 卸載時清理資源"""
        if self._socket_task:
            self._socket_task.cancel()
        await asyncio.to_thread(self.proxy_client.close)
        if self._session and not self._session.closed:
            await self._session.close()
    
    # Slash Commands
    # @app_commands.command(name="set-alert-channel", description="設定接收地震速報的頻道")
    # @app_commands.describe(channel="要接收速報的頻道", text="可選的附加文字訊息")
    # @app_commands.default_permissions(manage_guild=True)
    # @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    # @app_commands.allowed_installs(guilds=True, users=False)
    # async def set_warning_channel(self, interaction: discord.Interaction, channel: discord.TextChannel = None, text: str = ""):
    #     if not interaction.is_guild_integration():
    #         await interaction.response.send_message(t("oxwu.err.guild_only"), ephemeral=True)
    #         return
    #     if interaction.user.guild_permissions.manage_guild is False:
    #         await interaction.response.send_message(t("oxwu.err.no_permission"), ephemeral=True)
    #         return
    #     if channel:
    #         perms = channel.permissions_for(interaction.guild.me)
    #         if not (perms.view_channel and perms.send_messages):
    #             await interaction.response.send_message(t("oxwu.err.missing_channel_permission", channel=channel.mention), ephemeral=True)
    #             return
    #         set_server_config(interaction.guild_id, "oxwu_warning_channel", str(channel.id))
    #         set_server_config(interaction.guild_id, "oxwu_warning_channel_text", text)
    #         await interaction.response.send_message(f"✅ 已設定速報頻道為 {channel.mention}", ephemeral=True)
    #     else:
    #         # 移除設定
    #         set_server_config(interaction.guild_id, "oxwu_warning_channel", None)
    #         set_server_config(interaction.guild_id, "oxwu_warning_channel_text", None)
    #         await interaction.response.send_message("✅ 已移除速報頻道設定", ephemeral=True)
    
    @app_commands.command(name=app_commands.locale_str("set-report-channel", i18n_key="cmd.oxwu.earthquake.set_report_channel.name"), description=app_commands.locale_str("Set the channel that receives earthquake reports", i18n_key="cmd.oxwu.earthquake.set_report_channel.desc"))
    @app_commands.describe(channel=app_commands.locale_str("The channel to receive reports", i18n_key="cmd.oxwu.earthquake.set_report_channel.param.channel"), text=app_commands.locale_str("Optional extra text message", i18n_key="cmd.oxwu.earthquake.set_report_channel.param.text"))
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    @app_commands.allowed_installs(guilds=True, users=False)
    async def set_report_channel(self, interaction: discord.Interaction, channel: discord.TextChannel = None, text: str = ""):
        if not interaction.is_guild_integration():
            await interaction.response.send_message(t("oxwu.err.guild_only"), ephemeral=True)
            return
        if interaction.user.guild_permissions.manage_guild is False:
            await interaction.response.send_message(t("oxwu.err.no_permission"), ephemeral=True)
            return
        if channel:
            perms = channel.permissions_for(interaction.guild.me)
            if not (perms.view_channel and perms.send_messages):
                await interaction.response.send_message(t("oxwu.err.missing_channel_permission", channel=channel.mention), ephemeral=True)
                return
            set_server_config(interaction.guild_id, "oxwu_report_channel", str(channel.id))
            set_server_config(interaction.guild_id, "oxwu_report_channel_text", text)
            await interaction.response.send_message(t("oxwu.msg.report_channel_set", channel=channel.mention), ephemeral=True)
        else:
            # 移除設定
            set_server_config(interaction.guild_id, "oxwu_report_channel", None)
            set_server_config(interaction.guild_id, "oxwu_report_channel_text", None)
            await interaction.response.send_message(t("oxwu.msg.report_channel_cleared"), ephemeral=True)
    
    @app_commands.command(name=app_commands.locale_str("query-report", i18n_key="cmd.oxwu.earthquake.query_report.name"), description=app_commands.locale_str("Get the latest earthquake report", i18n_key="cmd.oxwu.earthquake.query_report.desc"))
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    @app_commands.allowed_installs(guilds=True, users=False)
    async def query_report(self, interaction: discord.Interaction):
        await interaction.response.defer()
        
        report = await self._fetch_report_info()
        if not report:
            await interaction.followup.send(t("oxwu.err.report_fetch_failed"), ephemeral=True)
            return
        
        report_time = report.get("time")
        cached_link, cwa_image_url = await self._fetch_cwa_media(report_time, attempts=1)
        screenshot_url = await self._report_screenshot(report_time) if report_time and not cwa_image_url else None
        
        embed = self._create_report_embed(report, screenshot_url, cwa_image_url)
        
        # 建立連結按鈕
        view = self._build_cwa_report_link_view(cached_link) if cached_link else None

        await interaction.followup.send(embed=embed, view=view)
    
    @app_commands.command(name=app_commands.locale_str("query-warning", i18n_key="cmd.oxwu.earthquake.query_warning.name"), description=app_commands.locale_str("Check the current earthquake early-warning status", i18n_key="cmd.oxwu.earthquake.query_warning.desc"))
    async def query_warning(self, interaction: discord.Interaction):
        await interaction.response.defer()
        
        info = await self._fetch_warning_info()
        if not info:
            await interaction.followup.send(t("oxwu.err.warning_fetch_failed"), ephemeral=True)
            return
        
        # 上傳截圖
        screenshot_url = await self._upload_screenshot_to_temp("warning")
        
        embed = self._create_warning_embed(info, screenshot_url)
        await interaction.followup.send(embed=embed)
    
    @app_commands.command(name=app_commands.locale_str("screenshot", i18n_key="cmd.oxwu.earthquake.screenshot.name"), description=app_commands.locale_str("Get a screenshot of the current OXWU display", i18n_key="cmd.oxwu.earthquake.screenshot.desc"))
    async def get_screenshot(self, interaction: discord.Interaction):
        await interaction.response.defer()
        
        screenshot = await self._fetch_screenshot("warning")
        if not screenshot:
            await interaction.followup.send(t("oxwu.err.screenshot_failed"), ephemeral=True)
            return
        
        file = discord.File(BytesIO(screenshot), filename="oxwu_screenshot.png")
        await interaction.followup.send(file=file)
    
    @app_commands.command(name=app_commands.locale_str("status", i18n_key="cmd.oxwu.earthquake.status.name"), description=app_commands.locale_str("View OXWU connection status", i18n_key="cmd.oxwu.earthquake.status.desc"))
    async def check_status(self, interaction: discord.Interaction):
        embed = discord.Embed(title=t("oxwu.embed.status_title"), color=discord.Color.blue())
        proxy_connected = bool(getattr(self.proxy_client, "_socket", None) and self.proxy_client._socket.connected)
        embed.add_field(name="Socket.IO", value=t("oxwu.value.connected") if proxy_connected else t("oxwu.value.disconnected"), inline=True)
        # 內部 API 位址只給 Bot 擁有者看，一般使用者只需要知道有沒有設定
        is_bot_owner = interaction.user.id in (config("owners", []) or [])
        if is_bot_owner:
            proxy_value = self.api_url or "not set"
        else:
            proxy_value = "configured" if self.api_url else "not set"
        embed.add_field(name="Proxy API", value=proxy_value, inline=False)
        embed.add_field(name="API Key", value="configured" if self.api_key else "missing", inline=True)
        embed.add_field(name=t("oxwu.field.last_warning_time"), value=self.last_warning_time or t("common.state.none"), inline=True)
        embed.add_field(name=t("oxwu.field.last_report_time"), value=self.last_report_time or t("common.state.none"), inline=True)
        
        # 在伺服器中才顯示頻道設定
        if interaction.guild_id:
            warning_ch = get_server_config(interaction.guild_id, "oxwu_warning_channel")
            report_ch = get_server_config(interaction.guild_id, "oxwu_report_channel")
            embed.add_field(
                name=t("oxwu.field.this_server_settings"),
                value=t(
                    "oxwu.value.channel_settings_lines",
                    warning_channel=f"<#{warning_ch}>" if warning_ch else t("common.state.unset"),
                    report_channel=f"<#{report_ch}>" if report_ch else t("common.state.unset"),
                ),
                inline=False
            )
        
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def _cleanup_oxwu():
    """關閉 OXWU 的 Socket.IO 連線和 aiohttp session"""
    global _oxwu_cog_instance
    if _oxwu_cog_instance is not None:
        try:
            await asyncio.to_thread(_oxwu_cog_instance.proxy_client.close)
            log("Closed Proxy Socket.IO connection", module_name="OXWU")
            if _oxwu_cog_instance._session and not _oxwu_cog_instance._session.closed:
                await _oxwu_cog_instance._session.close()
        except Exception as e:
            log(f"Error while shutting down: {e}", module_name="OXWU", level=logging.WARNING)


on_close_tasks.add(_cleanup_oxwu)

_oxwu_cog_instance = OXWU(bot)
asyncio.run(bot.add_cog(_oxwu_cog_instance))
