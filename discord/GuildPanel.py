from globalenv import (
    bot, get_server_config, set_server_config, get_db_connection, modules, config,
    panel_settings, register_panel_settings, localized_panel_settings,
)
from logger import log
import i18n
from automod_invites import INVITE_ALLOW_FLAGS, parse_allowed_server_ids
from i18n import t
from panel_values import AUTOMOD_LIMITS, MESSAGELESS_ACTION_FEATURES, automod_number, coerce_color, coerce_number, number_setting

if "Website" not in modules:
    raise ImportError("Website module is required for GuildPanel")

from Website import app
from flask import request, redirect, session, jsonify, render_template, url_for
import requests as http_requests
import json
import importlib
import urllib.parse
import re
import discord
from discord import app_commands
from discord.ext import commands
import asyncio
import uuid
import secrets

# ============= Settings alias =============
# The canonical dict lives in globalenv so any module can register before GuildPanel loads.
settings = panel_settings

# Re-export for convenience: modules loaded AFTER GuildPanel can do
#   from GuildPanel import register_settings
register_settings = register_panel_settings

ANTIBEAST_DEFAULT_ACTION = "kick AntiBeast: {time_window} 秒內觸發 {trigger_count} 次"
AUTOMOD_FEATURE_IDS = (
    "scamtrap",
    "escape_punish",
    "too_many_h1",
    "too_many_emojis",
    "anti_invite_link",
    "anti_uispam",
    "anti_raid",
    "anti_spam",
    "anti_voice_spam",
    "automod_detect",
    "flagged_user",
)
# 需以布林值往返的 automod 欄位（對應 AutoModerate.AUTOMOD_BOOLEAN_SETTINGS）
AUTOMOD_BOOLEAN_KEYS = (*INVITE_ALLOW_FLAGS, "log_into_voice_channel")


def _analyze_automod_action(feature_name, action, guild_id):
    from Moderate import analyze_action_string, analyze_member_join_action

    analyzer = analyze_member_join_action if feature_name in MESSAGELESS_ACTION_FEATURES else analyze_action_string
    return analyzer(action, guild_id)


def _normalize_webverify_country_mode(value):
    return {
        "blacklist": "blacklist",
        "blocklist": "blacklist",
        "whitelist": "whitelist",
        "allowlist": "whitelist",
    }.get(str(value or "").strip().lower(), "blacklist")


def _normalize_webverify_relation_ids(values, *, validate_exists=False):
    if isinstance(values, str):
        values = re.split(r"[,，\s]+", values)
    if not isinstance(values, (list, tuple, set)):
        values = []
    result = []
    for value in values:
        try:
            relation_id = str(uuid.UUID(str(value).strip()))
        except (ValueError, TypeError, AttributeError) as error:
            raise ValueError(t("err.panel.webverify_relation_id_invalid", relation_id=value)) from error
        if relation_id not in result:
            result.append(relation_id)
    if validate_exists and result:
        placeholders = ",".join("?" for _ in result)
        with get_db_connection() as conn:
            existing = {
                row[0]
                for row in conn.execute(
                    f"SELECT DISTINCT relation_id FROM webverify_user_relation WHERE relation_id IN ({placeholders})",
                    result,
                ).fetchall()
            }
        missing = [relation_id for relation_id in result if relation_id not in existing]
        if missing:
            raise ValueError(t("err.panel.webverify_relation_id_not_found", relation_id=missing[0]))
    return result


def _webverify_relation_ids_from_config(value):
    if not isinstance(value, dict):
        return set()
    relation = value.get("relation_blacklist")
    if not isinstance(relation, dict):
        return set()
    try:
        return set(_normalize_webverify_relation_ids(relation.get("relation_ids", [])))
    except ValueError:
        return set()


def _webverify_config_trigger(guild_id, value, previous_value):
    """Clear successful-action dedupe rows for relation IDs removed by any UI."""
    removed = _webverify_relation_ids_from_config(previous_value) - _webverify_relation_ids_from_config(value)
    if not removed:
        return
    with get_db_connection() as conn:
        conn.executemany(
            "DELETE FROM webverify_relation_action_history WHERE guild_id = ? AND relation_id = ?",
            [(int(guild_id), relation_id) for relation_id in removed],
        )
        conn.commit()


def _coerce_bool(value, *, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("true", "1", "yes", "on"):
            return True
        if normalized in ("false", "0", "no", "off", ""):
            return False
    raise ValueError(t("err.panel.invalid_boolean"))


def _fixlink_module():
    return importlib.import_module("FixLink")


def _stickymessage_module():
    return importlib.import_module("StickyMessage")


def _moderate_module():
    return importlib.import_module("Moderate")


def _run_panel_coroutine(coroutine, *, timeout=15):
    loop = getattr(bot, "loop", None)
    is_running = getattr(loop, "is_running", None)
    if callable(is_running) and is_running():
        return asyncio.run_coroutine_threadsafe(coroutine, loop).result(timeout=timeout)
    return asyncio.run(coroutine)


def _serialize_fixlink_config(value):
    return _fixlink_module().normalize_fixlink_config(value)


def _coerce_fixlink_config(value):
    if not isinstance(value, dict):
        raise ValueError(t("err.panel.fixlink_not_object"))

    fixlink = _fixlink_module()
    custom_platforms = []
    raw_custom_platforms = value.get("custom_platforms", [])
    if not isinstance(raw_custom_platforms, list):
        raise ValueError(t("err.panel.fixlink_custom_not_list"))
    if len(raw_custom_platforms) > fixlink.MAX_CUSTOM_PLATFORMS:
        raise ValueError(t("err.panel.fixlink_custom_limit", count=fixlink.MAX_CUSTOM_PLATFORMS))
    for raw_platform in raw_custom_platforms:
        custom_platforms.append(
            fixlink.normalize_custom_platform(raw_platform, custom_platforms)
        )

    preferred_fixers = dict(fixlink.DEFAULT_PREFERRED_FIXERS)
    raw_preferred = value.get("preferred_fixers", {})
    if not isinstance(raw_preferred, dict):
        raise ValueError(t("err.panel.fixlink_fixers_not_object"))
    for platform_name, fixer_name in raw_preferred.items():
        if platform_name not in fixlink.supported_platforms:
            raise ValueError(t("err.panel.fixlink_unknown_platform", platform=platform_name))
        if fixer_name not in fixlink.supported_platforms[platform_name]["fixers"]:
            raise ValueError(t("err.panel.fixlink_unsupported_fixer", platform=platform_name, fixer=fixer_name))
        preferred_fixers[platform_name] = fixer_name

    raw_disabled = value.get("disabled_platforms", [])
    if not isinstance(raw_disabled, list):
        raise ValueError(t("err.panel.fixlink_disabled_not_list"))
    allowed_disabled = set(fixlink.supported_platforms)
    allowed_disabled.update(f"custom:{item['id']}" for item in custom_platforms)
    disabled_platforms = []
    for item in raw_disabled:
        item = str(item).strip()
        if not item or item in disabled_platforms:
            continue
        if item in allowed_disabled:
            disabled_platforms.append(item)

    return {
        "enabled": _coerce_bool(value.get("enabled"), default=False),
        "remove_tracker": _coerce_bool(value.get("remove_tracker"), default=False),
        "webhook_mode": _coerce_bool(value.get("webhook_mode"), default=False),
        "webhook_only_with_tracker": _coerce_bool(
            value.get("webhook_only_with_tracker"),
            default=False,
        ),
        "disabled_platforms": disabled_platforms,
        "preferred_fixers": preferred_fixers,
        "custom_platforms": custom_platforms,
    }


def _serialize_antibeast_config(value):
    value = value if isinstance(value, dict) else {}
    kick = value.get("kick") if isinstance(value.get("kick"), dict) else {}
    raw_roles = value.get("bypass_roles")
    if not isinstance(raw_roles, list):
        raw_roles = []
    try:
        threshold = int(kick.get("threshold", 2))
    except (TypeError, ValueError):
        threshold = 2
    try:
        time_window = int(kick.get("time_window", 10))
    except (TypeError, ValueError):
        time_window = 10
    return {
        "enabled": bool(value.get("enabled", False)),
        "bypass_roles": [str(role_id) for role_id in raw_roles],
        "kick": {
            "enabled": bool(kick.get("enabled", False)),
            "threshold": min(max(threshold, 1), 20),
            "time_window": min(max(time_window, 5), 3600),
            "action": str(kick.get("action") or ANTIBEAST_DEFAULT_ACTION),
            "only_everyone_here": bool(kick.get("only_everyone_here", False)),
        },
    }


def _serialize_stickymessage_config(value):
    stickymessage = _stickymessage_module()
    config_value = stickymessage.normalize_config(value)
    return {
        "quiet_seconds": config_value["quiet_seconds"],
        "min_interval_seconds": config_value["min_interval_seconds"],
        "entries": [
            {
                "channel_id": str(entry["channel_id"]),
                "content": entry["content"],
                "allow_mentions": bool(entry.get("allow_mentions", False)),
            }
            for entry in config_value["entries"]
        ],
    }


def _coerce_stickymessage_config(value, guild_id=None):
    stickymessage = _stickymessage_module()
    normalized = stickymessage.normalize_config(value, strict=True)
    if guild_id is None:
        return normalized

    guild = bot.get_guild(int(guild_id))
    if guild is None:
        raise ValueError(t("err.panel.guild_not_found"))
    for entry in normalized["entries"]:
        channel = guild.get_channel(entry["channel_id"])
        if not isinstance(channel, discord.TextChannel) or channel.type not in (
            discord.ChannelType.text,
            discord.ChannelType.news,
        ):
            raise ValueError(t("err.panel.sticky_invalid_channel", channel=entry["channel_id"]))
    return normalized


def _coerce_antibeast_config(value, guild_id=None):
    if not isinstance(value, dict):
        raise ValueError(t("err.panel.antibeast_not_object"))

    current = get_server_config(guild_id, "antibeast", {}) if guild_id is not None else {}
    if not isinstance(current, dict):
        current = {}

    raw_roles = value.get("bypass_roles", [])
    if not isinstance(raw_roles, list):
        raise ValueError(t("err.panel.antibeast_bypass_not_list"))
    bypass_roles = []
    for raw_role_id in raw_roles:
        try:
            role_id = int(raw_role_id)
        except (TypeError, ValueError) as error:
            raise ValueError(t("err.panel.antibeast_bypass_invalid")) from error
        if role_id not in bypass_roles:
            bypass_roles.append(role_id)

    raw_kick = value.get("kick", {})
    if not isinstance(raw_kick, dict):
        raise ValueError(t("err.panel.antibeast_kick_not_object"))
    try:
        threshold = int(raw_kick.get("threshold", 2))
        time_window = int(raw_kick.get("time_window", 10))
    except (TypeError, ValueError) as error:
        raise ValueError(t("err.panel.antibeast_numbers_invalid")) from error
    if not 1 <= threshold <= 20:
        raise ValueError(t("err.panel.antibeast_threshold_range"))
    if not 5 <= time_window <= 3600:
        raise ValueError(t("err.panel.antibeast_window_range"))

    action = str(raw_kick.get("action") or ANTIBEAST_DEFAULT_ACTION).strip()
    from Moderate import analyze_action_string

    analysis = analyze_action_string(action, guild_id)
    if not analysis["valid"]:
        raise ValueError(t("err.panel.antibeast_action_invalid", error=analysis["error"]))
    if analysis["requires_confirmation"]:
        raise ValueError(analysis["confirmation"])

    return {
        "enabled": _coerce_bool(value.get("enabled"), default=False),
        "bypass_roles": bypass_roles,
        "rule_id": current.get("rule_id"),
        "everyone_mention_before": current.get("everyone_mention_before"),
        "kick": {
            "enabled": _coerce_bool(raw_kick.get("enabled"), default=False),
            "threshold": threshold,
            "time_window": time_window,
            "action": analysis["normalized"],
            "only_everyone_here": _coerce_bool(
                raw_kick.get("only_everyone_here"),
                default=False,
            ),
        },
    }


async def _apply_antibeast_panel_config(guild_id, value, previous_value=None):
    cog = bot.get_cog("antibeast")
    if cog is None:
        importlib.import_module("AntiBeast")
        cog = bot.get_cog("antibeast")
    if cog is None:
        raise RuntimeError(t("err.panel.antibeast_unavailable"))

    guild = bot.get_guild(int(guild_id))
    if guild is None:
        raise RuntimeError(t("err.panel.guild_not_found"))

    async with cog._guild_lock(guild.id):
        config = cog._get_config(guild.id)
        # Do not store the whole POST before taking this lock: a role sync or
        # slash command may have been saving its own changes at the same time.
        previous = _serialize_antibeast_config(previous_value if previous_value is not None else config)
        latest = _serialize_antibeast_config(config)
        submitted = _serialize_antibeast_config(value)
        edits = {}
        for key in ("enabled", "bypass_roles", "kick"):
            if key not in value or submitted[key] == previous[key]:
                continue
            if latest[key] != previous[key] and latest[key] != submitted[key]:
                raise ValueError(t("antibeast.err.save_conflict"))
            edits[key] = value[key]
        was_enabled = config["enabled"]
        config.update(edits)
        should_sync = (
            was_enabled or config["enabled"]
            or config.get("rule_id") is not None
            or config.get("everyone_mention_before") is not None
        )
        if should_sync:
            await cog._apply_state(
                guild,
                config,
                enabled=config["enabled"],
                reason="AntiBeast updated from server settings panel",
            )
        return cog._save_sync_fields(guild.id, config, **{key: config[key] for key in edits})

# ============= Server-side guild cache =============
# Keyed by user ID -> list of {id, permissions}
_guild_cache: dict[str, list[dict]] = {}

# ============= Discord OAuth2 =============
DISCORD_API = "https://discord.com/api/v10"
OAUTH2_CLIENT_SECRET = config("client_secret", "")
OAUTH2_REDIRECT_URI = config("website_url", "http://localhost:8080").rstrip("/") + "/panel/callback"
# 從 Discord 等外部連結進入面板時要先經過 /panel/auth，由伺服器產生 OAuth2 state 後再跳轉
PANEL_AUTH_URL = config("website_url", "http://localhost:8080").rstrip("/") + "/panel/auth"
OAUTH2_SCOPES = "identify guilds"
MANAGE_GUILD = 0x20


def _get_oauth2_url(state: str):
    params = urllib.parse.urlencode({
        "client_id": str(bot.user.id),
        "redirect_uri": OAUTH2_REDIRECT_URI,
        "response_type": "code",
        "scope": OAUTH2_SCOPES,
        "prompt": "none",
        "state": state,
    })
    return f"{DISCORD_API}/oauth2/authorize?{params}"


def _exchange_code(code: str):
    return http_requests.post(
        f"{DISCORD_API}/oauth2/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": OAUTH2_REDIRECT_URI,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        auth=(str(bot.user.id), OAUTH2_CLIENT_SECRET),
    ).json()


def _get_user(token: str):
    return http_requests.get(
        f"{DISCORD_API}/users/@me",
        headers={"Authorization": f"Bearer {token}"},
    ).json()


def _get_guilds(token: str):
    return http_requests.get(
        f"{DISCORD_API}/users/@me/guilds",
        headers={"Authorization": f"Bearer {token}"},
    ).json()


def _has_manage(perms: int) -> bool:
    """MANAGE_GUILD or ADMINISTRATOR"""
    return bool(perms & MANAGE_GUILD) or bool(perms & 0x8)


def _current_user():
    return session.get("panel_user")


def _current_guilds():
    """Get guilds from server-side cache (not from cookie)."""
    user = _current_user()
    if not user:
        return []
    return _guild_cache.get(user["id"], [])


# ============= Auth decorators =============

def _require_auth(f):
    from functools import wraps

    @wraps(f)
    def wrapper(*args, **kwargs):
        if _current_user() is None:
            if request.path.startswith("/api/"):
                return jsonify({"error": t("err.panel.unauthorized")}), 401
            return redirect(url_for("panel_login"))
        return f(*args, **kwargs)

    return wrapper


def _require_guild(f):
    from functools import wraps

    @wraps(f)
    def wrapper(*args, **kwargs):
        guild_id = kwargs.get("guild_id") or (args[0] if args else None)
        if _current_user() is None:
            return jsonify({"error": t("err.panel.unauthorized")}), 401
        # permission check
        guilds = _current_guilds()
        guild = next((g for g in guilds if str(g["id"]) == str(guild_id)), None)
        if guild is None or not _has_manage(guild.get("permissions", 0)):
            return jsonify({"error": t("err.panel.forbidden")}), 403
        # bot membership check
        if bot.get_guild(int(guild_id)) is None:
            return jsonify({"error": t("err.panel.bot_not_in_guild")}), 404
        return f(*args, **kwargs)

    return wrapper


# ============= Page routes =============

@app.route("/panel/login")
def panel_login():
    if _current_user():
        return redirect(url_for("panel_index"))
    # return render_template("panel_login.html", bot=bot, gtag=config("website_gtag", ""))
    return redirect(url_for("panel_auth"))


@app.route("/panel/auth")
def panel_auth():
    # OAuth2 state：防止登入 CSRF（攻擊者把自己的 code 塞給受害者，讓受害者登入成攻擊者帳號）
    state = secrets.token_urlsafe(32)
    session["panel_oauth_state"] = state
    return redirect(_get_oauth2_url(state))


@app.route("/panel/callback")
def panel_callback():
    code = request.args.get("code")
    expected_state = session.pop("panel_oauth_state", None)
    if not code or not expected_state or not secrets.compare_digest(request.args.get("state", ""), expected_state):
        return redirect(url_for("panel_login"))
    try:
        token_data = _exchange_code(code)
        if "access_token" not in token_data:
            log(f"OAuth2 失敗: {token_data}", module_name="GuildPanel")
            return redirect(url_for("panel_login"))
        token = token_data["access_token"]
        user_data = _get_user(token)
        user_id = user_data.get("id")
        session["panel_user"] = {
            "id": user_id,
            "username": user_data.get("username"),
            "global_name": user_data.get("global_name"),
            "avatar": user_data.get("avatar"),
        }
        # Store guilds server-side to avoid cookie size limit
        _guild_cache[user_id] = [
            {"id": g["id"], "permissions": int(g.get("permissions", 0))}
            for g in _get_guilds(token)
        ]
        return redirect(url_for("panel_index"))
    except Exception as e:
        log(f"OAuth2 callback 錯誤: {e}", module_name="GuildPanel")
        return redirect(url_for("panel_login"))


@app.route("/panel/logout")
def panel_logout():
    user = _current_user()
    if user:
        _guild_cache.pop(user["id"], None)
    session.pop("panel_user", None)
    return redirect(url_for("panel_login"))


@app.route("/panel/")
@_require_auth
def panel_index():
    user = _current_user()
    guilds = _current_guilds()
    manageable = []
    for g in guilds:
        if _has_manage(g.get("permissions", 0)):
            bg = bot.get_guild(int(g["id"]))
            if bg:
                manageable.append({
                    "id": g["id"],
                    "name": bg.name,
                    "member_count": bg.member_count,
                    "icon_url": str(bg.icon.url) if bg.icon else None,
                })
    return render_template("panel.html", bot=bot, user=user, guilds=manageable, gtag=config("website_gtag", ""))


@app.route("/panel/guild/<guild_id>")
@_require_auth
def panel_guild_page(guild_id):
    user = _current_user()
    guilds = _current_guilds()
    guild = next((g for g in guilds if str(g["id"]) == str(guild_id)), None)
    if guild is None or not _has_manage(guild.get("permissions", 0)):
        return redirect(url_for("panel_index"))
    bg = bot.get_guild(int(guild_id))
    if bg is None:
        return redirect(url_for("panel_index"))

    # Build a JSON-safe copy of the registry (strip callables), localized
    # to the request locale. default_i18n_key settings additionally carry a
    # rendered "default_display" so the front-end can show it as a placeholder.
    safe_settings = {}
    for mod, data in localized_panel_settings().items():
        entries = []
        for s in data["settings"]:
            entry = {k: v for k, v in s.items() if k != "trigger"}
            if s.get("default_i18n_key"):
                entry["default_display"] = t(s["default_i18n_key"])
            entries.append(entry)
        safe_settings[mod] = {
            "display_name": data["display_name"],
            "description": data.get("description", ""),
            "icon": data.get("icon", "⚙️"),
            "settings": entries,
        }

    return render_template(
        "panel_guild.html",
        bot=bot,
        user=user,
        guild=bg,
        settings_json=json.dumps(safe_settings, ensure_ascii=False),
        gtag=config("website_gtag", ""),
    )


# ============= API routes =============

@app.route("/api/panel/guild/<guild_id>/settings")
@_require_auth
@_require_guild
def api_get_settings(guild_id):
    gid = int(guild_id)
    result = {}
    for mod, data in settings.items():
        ms = {}
        for s in data["settings"]:
            val = get_server_config(gid, s["database_key"], s.get("default"))
            if s.get("type") in ("number", "float"):
                try:
                    val = coerce_number(s, val, t)
                except ValueError:
                    val = s.get("default")
            if s.get("type") == "automod_config":
                val = dict(val) if isinstance(val, dict) else {}
                if "flagged_user" not in val:
                    legacy_channel = get_server_config(gid, "flagged_user_onjoin_channel")
                    if legacy_channel:
                        val["flagged_user"] = {
                            "enabled": True,
                            "log_channel": str(legacy_channel),
                            "action": "",
                            "action_source": "both",
                            "local_match_mode": "active",
                        }
            ms[s["database_key"]] = _serialize(val, s.get("type", "string"), guild_id=gid)
        result[mod] = ms
    return jsonify(result)


@app.route("/api/panel/guild/<guild_id>/settings", methods=["POST"])
@_require_auth
@_require_guild
def api_set_settings(guild_id):
    gid = int(guild_id)
    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({"error": t("err.panel.no_data")}), 400

    mod_name = payload.get("module")
    key = payload.get("key")
    value = payload.get("value")

    if not mod_name or not key:
        return jsonify({"error": t("err.panel.missing_module_or_key")}), 400
    if mod_name not in settings:
        return jsonify({"error": t("err.panel.unknown_module")}), 400

    setting = next((s for s in settings[mod_name]["settings"] if s["database_key"] == key), None)
    if setting is None:
        return jsonify({"error": t("err.panel.unknown_setting")}), 400

    previous_value = get_server_config(gid, key, setting.get("default"))

    try:
        value = _coerce(value, setting.get("type", "string"), guild_id=gid, setting=setting)
    except (ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400

    # default_i18n_key 設定：空值或等於任一語言渲染出的預設值時存 None，
    # 避免把「渲染後的預設」寫進 guild 資料（之後就無法跟著語言變動了）
    if setting.get("default_i18n_key"):
        rendered_defaults = {
            i18n.t(setting["default_i18n_key"], locale=loc)
            for loc in i18n.available_locales()
        }
        if value is None or (isinstance(value, str) and
                             (not value.strip() or value.strip() in rendered_defaults)):
            value = None

    if setting.get("action_context") == "member_join":
        if value is None or not str(value).strip():
            value = None
        else:
            analysis = _moderate_module().analyze_member_join_action(str(value), gid)
            if not analysis["valid"]:
                return jsonify({
                    "error": analysis["error"],
                    "action_analysis": analysis,
                }), 400
            if analysis["requires_confirmation"]:
                return jsonify({
                    "error": analysis["confirmation"],
                    "action_analysis": analysis,
                }), 400
            value = analysis["normalized"]

    if setting.get("type") == "automod_config":
        for feature_name, feature_config in (value or {}).items():
            if not isinstance(feature_config, dict):
                continue
            action = feature_config.get("action")
            if action is None or not str(action).strip():
                continue
            analysis = _analyze_automod_action(feature_name, str(action), gid)
            if not analysis["valid"]:
                return jsonify({
                    "error": t("err.panel.automod_action_invalid",
                               feature=feature_name, error=analysis["error"]),
                    "action_analysis": analysis,
                }), 400
            if analysis["requires_confirmation"]:
                return jsonify({
                    "error": analysis["confirmation"],
                    "action_analysis": analysis,
                }), 400
            feature_config["action"] = analysis["normalized"]

    if setting.get("type") == "autoreply_list":
        autoreply_limit = int(get_server_config(gid, "autoreply_limit", 50) or 50)
        if len(value or []) > autoreply_limit:
            return jsonify({
                "error": t("err.panel.autoreply_limit", count=autoreply_limit),
            }), 400

    if setting.get("type") == "stickymessage_config":
        stickymessage = _stickymessage_module()
        current = stickymessage.normalize_config(previous_value)
        current_channels = {entry["channel_id"] for entry in current["entries"]}
        submitted_channels = {entry["channel_id"] for entry in value["entries"]}
        added_channels = submitted_channels - current_channels
        limit = stickymessage.get_stickymessage_limit(gid)
        if added_channels and len(value["entries"]) > limit:
            return jsonify({
                "error": t("err.panel.sticky_limit", count=limit),
            }), 400

    if setting.get("type") == "moderation_announcement_config":
        guild = bot.get_guild(gid)
        if guild is None:
            return jsonify({"error": t("err.panel.guild_not_found_preview")}), 400
        try:
            _run_panel_coroutine(
                _moderate_module().preview_moderation_announcement(
                    guild,
                    config_value=value,
                )
            )
        except Exception as error:
            return jsonify({"error": str(error)}), 400

    trigger = setting.get("trigger")
    if setting.get("type") == "antibeast_config":
        try:
            value = _run_panel_coroutine(trigger(gid, value, previous_value))
        except ValueError as error:
            return jsonify({"error": str(error)}), 409
        except Exception as error:
            log(f"AntiBeast sync failed: {type(error).__name__}", module_name="GuildPanel")
            return jsonify({"error": t("err.panel.save_failed")}), 500
    elif not set_server_config(gid, key, value):
        return jsonify({"error": t("err.panel.save_failed")}), 500
    elif callable(trigger):
        try:
            import asyncio, inspect
            trigger_args = (gid, value, previous_value) if setting.get("trigger_with_previous") else (gid, value)
            if inspect.iscoroutinefunction(trigger):
                asyncio.run_coroutine_threadsafe(trigger(*trigger_args), bot.loop)
            else:
                trigger(*trigger_args)
        except Exception as e:
            log(f"Trigger error {mod_name}.{key}: {e}", module_name="GuildPanel")

    user = _current_user()
    log(
        f"面板設定變更: {mod_name}.{key} = {value} "
        f"(Guild: {gid}, User: {user.get('username', '?') if user else '?'})",
        module_name="GuildPanel",
    )
    return jsonify({
        "success": True,
        "value": _serialize(value, setting.get("type", "string"), guild_id=gid),
    })


@app.route("/api/panel/guild/<guild_id>/action-preview", methods=["POST"])
@_require_auth
@_require_guild
def api_action_preview(guild_id):
    payload = request.get_json(silent=True) or {}
    action = str(payload.get("action") or "")
    feature = str(payload.get("feature") or "")
    if payload.get("context") == "member_join":
        return jsonify(_moderate_module().analyze_member_join_action(action, int(guild_id)))
    return jsonify(_analyze_automod_action(feature, action, int(guild_id)))


@app.route("/api/panel/guild/<guild_id>/moderation-announcement-preview", methods=["POST"])
@_require_auth
@_require_guild
def api_moderation_announcement_preview(guild_id):
    payload = request.get_json(silent=True) or {}
    guild = bot.get_guild(int(guild_id))
    if guild is None:
        return jsonify({"error": t("err.panel.guild_not_found")}), 404
    try:
        config_value = _moderate_module().normalize_moderation_announcement_config(payload)
        content, embed, case_id = _run_panel_coroutine(
            _moderate_module().preview_moderation_announcement(
                guild,
                config_value=config_value,
            )
        )
    except Exception as error:
        return jsonify({"error": str(error)}), 400
    return jsonify({
        "success": True,
        "content": content,
        "embed": embed.to_dict() if embed else None,
        "case_id": case_id,
    })


@app.route("/api/panel/guild/<guild_id>/channels")
@_require_auth
@_require_guild
def api_channels(guild_id):
    bg = bot.get_guild(int(guild_id))
    channels = []
    for ch in sorted(bg.channels, key=lambda c: c.position):
        d = {
            "id": str(ch.id),
            "name": ch.name,
            "type": str(ch.type).split(".")[-1],
            "position": ch.position,
        }
        if hasattr(ch, "category") and ch.category:
            d["category"] = ch.category.name
            d["category_id"] = str(ch.category.id)
        channels.append(d)
    return jsonify(channels)


@app.route("/api/panel/guild/<guild_id>/roles")
@_require_auth
@_require_guild
def api_roles(guild_id):
    bg = bot.get_guild(int(guild_id))
    roles = []
    for r in sorted(bg.roles, key=lambda r: r.position, reverse=True):
        if r.is_default():
            continue
        roles.append({
            "id": str(r.id),
            "name": r.name,
            "color": str(r.color),
            "position": r.position,
        })
    return jsonify(roles)

# get autoreply limit
@app.route("/api/panel/guild/<guild_id>/autoreply_limit")
@_require_auth
@_require_guild
def api_autoreply_limit(guild_id):
    gid = int(guild_id)
    limit = int(get_server_config(gid, "autoreply_limit", 50) or 50)
    return jsonify({"limit": limit})


@app.route("/api/panel/guild/<guild_id>/stickymessage_limit")
@_require_auth
@_require_guild
def api_stickymessage_limit(guild_id):
    return jsonify({"limit": _stickymessage_module().get_stickymessage_limit(int(guild_id))})


@app.route("/api/panel/guild/<guild_id>/stickymessage/publish", methods=["POST"])
@_require_auth
@_require_guild
def api_publish_stickymessage(guild_id):
    payload = request.get_json(silent=True) or {}
    raw_channel_id = payload.get("channel_id")
    if raw_channel_id is None or not str(raw_channel_id).isdigit():
        return jsonify({"error": t("err.panel.invalid_channel_id")}), 400
    cog = bot.get_cog("StickyMessage")
    if cog is None:
        return jsonify({"error": t("err.panel.sticky_unavailable")}), 503
    try:
        future = asyncio.run_coroutine_threadsafe(
            cog.publish_entry(int(guild_id), int(raw_channel_id), notify_mentions=True),
            bot.loop,
        )
        future.result(timeout=30)
    except Exception as error:
        return jsonify({"error": str(error) or t("err.panel.sticky_publish_failed")}), 400
    return jsonify({"success": True})


# ============= Value serialization =============

def _serialize(value, stype, guild_id=None):
    """Convert values to JSON-safe types. IDs -> strings to avoid JS precision loss."""
    if value is None:
        return None
    if stype in ("channel", "voice_channel", "category", "role"):
        return str(value)
    if stype in ("role_list", "channel_list"):
        if isinstance(value, list):
            return [str(v) for v in value]
        return []
    if stype == "autoreply_list":
        if not isinstance(value, list):
            return []
        out = []
        for item in value:
            if not isinstance(item, dict):
                continue
            out.append({
                "trigger": list(item.get("trigger", []) or []),
                "response": list(item.get("response", []) or []),
                "mode": str(item.get("mode", "contains")),
                "reply": bool(item.get("reply", False)),
                "channel_mode": str(item.get("channel_mode", "all")),
                "channels": [str(c) for c in (item.get("channels") or [])],
                "random_chance": int(item.get("random_chance", 100)),
            })
        return out
    if stype == "automod_config":
        if not isinstance(value, dict):
            return {}
        out = {}
        for feat in AUTOMOD_FEATURE_IDS:
            data = value.get(feat)
            if not isinstance(data, dict):
                out[feat] = {"enabled": False}
                continue
            row = {"enabled": bool(data.get("enabled", False))}
            for key, item_value in data.items():
                if key == "enabled" or item_value is None:
                    continue
                if key in AUTOMOD_BOOLEAN_KEYS:
                    row[key] = _coerce_bool(item_value)
                elif key == "allowed_server_ids":
                    # Discord ID 超過 JavaScript 安全整數範圍。
                    row[key] = [str(server_id) for server_id in parse_allowed_server_ids(item_value, strict=False)]
                elif key == "ignore_channels":
                    raw_channels = item_value if isinstance(item_value, list) else re.findall(r"\d+", str(item_value))
                    row[key] = [str(channel_id) for channel_id in raw_channels if str(channel_id).isdigit()]
                elif key in ("channel_id", "log_channel"):
                    row[key] = str(item_value)
                else:
                    row[key] = item_value
            out[feat] = row
        return out
    if stype == "fixlink_config":
        return _serialize_fixlink_config(value)
    if stype == "antibeast_config":
        return _serialize_antibeast_config(value)
    if stype == "stickymessage_config":
        return _serialize_stickymessage_config(value)
    if stype == "moderation_announcement_config":
        return _moderate_module().normalize_moderation_announcement_config(value)
    if stype == "webverify_config":
        if not isinstance(value, dict):
            return {}
        out = {}
        out["enabled"] = bool(value.get("enabled", False))
        out["captcha_type"] = str(value.get("captcha_type", "turnstile"))
        out["unverified_role_id"] = str(value["unverified_role_id"]) if value.get("unverified_role_id") is not None else None
        out["autorole_enabled"] = bool(value.get("autorole_enabled", False))
        out["autorole_trigger"] = str(value.get("autorole_trigger", "always"))
        try:
            out["min_age"] = int(value.get("min_age", 7))
        except (TypeError, ValueError):
            out["min_age"] = 7
        notify = value.get("notify")
        if isinstance(notify, dict):
            out["notify"] = {
                "type": str(notify.get("type", "dm")),
                "channel_id": str(notify["channel_id"]) if notify.get("channel_id") is not None else None,
                "title": str(notify.get("title", "伺服器網頁驗證")),
                "message": str(notify.get("message", "請點擊下方按鈕進行網頁驗證：")),
            }
        else:
            out["notify"] = {"type": "dm", "channel_id": None, "title": "伺服器網頁驗證", "message": "請點擊下方按鈕進行網頁驗證："}
        country = value.get("webverify_country_alert")
        if isinstance(country, dict):
            out["webverify_country_alert"] = {
                "enabled": bool(country.get("enabled", False)),
                "mode": _normalize_webverify_country_mode(country.get("mode")),
                "countries": list(dict.fromkeys(str(code).strip().upper() for code in (country.get("countries") or []) if re.fullmatch(r"[A-Za-z]{2}", str(code).strip()))),
                "channel_id": str(country["channel_id"]) if country.get("channel_id") is not None else None,
            }
        else:
            out["webverify_country_alert"] = {"enabled": False, "mode": "blacklist", "countries": [], "channel_id": None}
        relation = value.get("relation_blacklist")
        if isinstance(relation, dict):
            out["relation_blacklist"] = {
                "enabled": bool(relation.get("enabled", False)),
                "relation_ids": _normalize_webverify_relation_ids(relation.get("relation_ids", [])),
                "action": str(relation.get("action", "") or ""),
                "channel_id": str(relation["channel_id"]) if relation.get("channel_id") is not None else None,
            }
        else:
            out["relation_blacklist"] = {"enabled": False, "relation_ids": [], "action": "", "channel_id": None}
        return out
    return value


# ============= Value coercion =============

def _coerce(value, stype, guild_id=None, *, setting=None):
    if setting and setting.get("database_key") == "custom_prefix":
        # The literal string "none" is a valid prefix, not a select sentinel.
        return str(value) if value is not None and str(value).strip() else None
    if stype in ("number", "float"):
        return coerce_number(setting or {"type": stype}, value, t)
    if stype == "color":
        return coerce_color(value, t)
    if stype == "moderation_announcement_config" and not isinstance(value, dict):
        raise ValueError(t("gettingstarted.compound.announcement_editor"))
    if stype == "antibeast_config":
        return _coerce_antibeast_config(value, guild_id=guild_id)
    if value is None or value == "" or value == "none":
        return None

    if stype in ("channel", "voice_channel", "category", "role"):
        return int(value)

    if stype == "role_list":
        if isinstance(value, list):
            return [int(v) for v in value if v]
        return []

    if stype == "channel_list":
        if isinstance(value, list):
            return [int(v) for v in value if v]
        return []

    if stype == "fixlink_config":
        return _coerce_fixlink_config(value)

    if stype == "stickymessage_config":
        return _coerce_stickymessage_config(value, guild_id=guild_id)

    if stype == "moderation_announcement_config":
        return _moderate_module().normalize_moderation_announcement_config(value)

    if stype == "autoreply_list":
        if not isinstance(value, list):
            return []
        out = []
        for item in value:
            if not isinstance(item, dict):
                continue
            trigger = item.get("trigger")
            if isinstance(trigger, str):
                trigger = [t.strip() for t in trigger.split(",") if t.strip()]
            else:
                trigger = [str(x).strip() for x in (trigger or []) if str(x).strip()]
            response = item.get("response")
            if isinstance(response, str):
                response = [r.strip() for r in response.split(",") if r.strip()]
            else:
                response = [str(x).strip() for x in (response or []) if str(x).strip()]
            if not trigger or not response:
                continue
            channels_raw = item.get("channels") or []
            channels = [int(c) for c in channels_raw if c is not None and str(c).strip() and str(c).isdigit()]
            mode = str(item.get("mode", "contains")).strip() or "contains"
            if mode not in ("contains", "equals", "starts_with", "ends_with", "regex"):
                mode = "contains"
            channel_mode = str(item.get("channel_mode", "all")).strip() or "all"
            if channel_mode not in ("all", "whitelist", "blacklist"):
                channel_mode = "all"
            try:
                random_chance = int(item.get("random_chance", 100))
                random_chance = max(1, min(100, random_chance))
            except (TypeError, ValueError):
                random_chance = 100
            out.append({
                "trigger": trigger,
                "response": response,
                "mode": mode,
                "reply": bool(item.get("reply", False)),
                "channel_mode": channel_mode,
                "channels": channels,
                "random_chance": random_chance,
            })
        return out

    if stype == "automod_config":
        if not isinstance(value, dict):
            return {}
        out = {}
        for feat in AUTOMOD_FEATURE_IDS:
            data = value.get(feat)
            if not isinstance(data, dict):
                out[feat] = {"enabled": False}
                continue
            row = {"enabled": _coerce_bool(data.get("enabled"), default=False)}
            for k, v in data.items():
                if k == "enabled":
                    continue
                if (feat, k) in AUTOMOD_LIMITS:
                    row[k] = str(automod_number(feat, k, v, translate=t))
                    continue
                if feat == "escape_punish" and k == "duration":
                    _moderate_module().escape_ban_seconds(v)
                    row[k] = str(v).strip()
                    continue
                if v is None:
                    continue
                if k in AUTOMOD_BOOLEAN_KEYS:
                    if isinstance(v, bool):
                        row[k] = v
                    else:
                        row[k] = str(v).strip().lower() in ("true", "1", "yes", "on")
                    continue
                if k == "allowed_server_ids":
                    row[k] = parse_allowed_server_ids(v)
                    continue
                if k == "ignore_channels":
                    if isinstance(v, list):
                        row[k] = [int(ch) for ch in v if ch is not None and str(ch).strip().isdigit()]
                    else:
                        row[k] = [int(ch) for ch in re.findall(r"\d+", str(v))]
                    continue
                row[k] = str(v) if not isinstance(v, str) else v
            if feat == "escape_punish" and row["enabled"] and "duration" not in row:
                raise ValueError(t("automoderate.err.escape_duration"))
            if feat == "scamtrap" and "channel_id" in row:
                row["channel_id"] = str(row["channel_id"])
            if feat in ("automod_detect", "flagged_user") and "log_channel" in row:
                row["log_channel"] = str(row["log_channel"])
            if feat == "flagged_user":
                row.setdefault("action_source", "both")
                row.setdefault("local_match_mode", "active")
                if row["action_source"] not in ("local", "api", "both"):
                    raise ValueError("flagged_user.action_source 只接受 local、api 或 both")
                if row["local_match_mode"] not in ("active", "history"):
                    raise ValueError("flagged_user.local_match_mode 只接受 active 或 history")
            if feat == "anti_voice_spam":
                row.setdefault("detect_mode", "same_channel")
                row.setdefault("log_into_voice_channel", True)
                if row["detect_mode"] not in ("same_channel", "any_channel"):
                    raise ValueError("anti_voice_spam.detect_mode 只接受 same_channel 或 any_channel")
            out[feat] = row
        return out

    if stype == "boolean":
        if isinstance(value, bool):
            return value
        return str(value).lower() in ("true", "1", "yes")

    if stype in ("string", "text", "select"):
        return str(value) if value is not None else None

    if stype == "webverify_config":
        if not isinstance(value, dict):
            return {}
        out = {}
        out["enabled"] = bool(value.get("enabled", False))
        ct = str(value.get("captcha_type", "turnstile")).strip().lower()
        if ct not in ("none", "turnstile", "recaptcha"):
            ct = "turnstile"
        out["captcha_type"] = ct
        ur = value.get("unverified_role_id")
        out["unverified_role_id"] = int(ur) if ur is not None and str(ur).strip() and str(ur).isdigit() else None
        out["autorole_enabled"] = bool(value.get("autorole_enabled", False))
        tr = str(value.get("autorole_trigger", "always")).strip() or "always"
        out["autorole_trigger"] = tr
        try:
            out["min_age"] = max(0, int(value.get("min_age", 7)))
        except (TypeError, ValueError):
            out["min_age"] = 7
        notify = value.get("notify")
        if isinstance(notify, dict):
            nt = str(notify.get("type", "dm")).strip().lower()
            if nt not in ("dm", "channel", "both"):
                nt = "dm"
            nc = notify.get("channel_id")
            nc = int(nc) if nc is not None and str(nc).strip() and str(nc).isdigit() else None
            out["notify"] = {
                "type": nt,
                "channel_id": nc,
                "title": str(notify.get("title", "伺服器網頁驗證")) or "伺服器網頁驗證",
                "message": str(notify.get("message", "請點擊下方按鈕進行網頁驗證：")) or "請點擊下方按鈕進行網頁驗證：",
            }
        else:
            out["notify"] = {"type": "dm", "channel_id": None, "title": "伺服器網頁驗證", "message": "請點擊下方按鈕進行網頁驗證："}
        guild = bot.get_guild(int(guild_id)) if guild_id is not None else None
        country = value.get("webverify_country_alert")
        if isinstance(country, dict):
            cm = _normalize_webverify_country_mode(country.get("mode"))
            cc = country.get("countries")
            if isinstance(cc, str):
                cc = [c.strip().upper() for c in cc.split(",") if c.strip()]
            elif isinstance(cc, list):
                cc = [str(c).strip().upper() for c in cc if str(c).strip()]
            else:
                cc = []
            invalid_cc = [code for code in cc if not re.fullmatch(r"[A-Z]{2}", code)]
            if invalid_cc:
                raise ValueError(t("err.panel.webverify_country_code_invalid", code=invalid_cc[0]))
            cc = list(dict.fromkeys(cc))
            ch_id = country.get("channel_id")
            ch_id = int(ch_id) if ch_id is not None and str(ch_id).strip() and str(ch_id).isdigit() else None
            country_enabled = bool(country.get("enabled", False))
            if country_enabled and not cc:
                raise ValueError(t("err.panel.webverify_country_codes_required"))
            if country_enabled and ch_id is None:
                raise ValueError(t("err.panel.webverify_country_channel_required"))
            if country_enabled and guild is not None:
                channel = guild.get_channel(ch_id)
                permissions = channel.permissions_for(guild.me) if channel and guild.me else None
                if (
                    channel is None
                    or permissions is None
                    or not permissions.view_channel
                    or not permissions.send_messages
                    or not permissions.embed_links
                ):
                    raise ValueError(t("err.panel.webverify_alert_channel_permissions"))
            out["webverify_country_alert"] = {
                "enabled": country_enabled,
                "mode": cm,
                "countries": cc,
                "channel_id": ch_id,
            }
        else:
            out["webverify_country_alert"] = {"enabled": False, "mode": "blacklist", "countries": [], "channel_id": None}
        relation = value.get("relation_blacklist")
        if isinstance(relation, dict):
            relation_ids = _normalize_webverify_relation_ids(
                relation.get("relation_ids", []),
                validate_exists=bool(relation.get("relation_ids")),
            )
            action = str(relation.get("action", "") or "").strip()
            channel_id = relation.get("channel_id")
            channel_id = int(channel_id) if channel_id is not None and str(channel_id).strip() and str(channel_id).isdigit() else None
            enabled = bool(relation.get("enabled", False))
            if enabled:
                if not relation_ids:
                    raise ValueError(t("err.panel.webverify_relation_ids_required"))
                if channel_id is None:
                    raise ValueError(t("err.panel.webverify_relation_channel_required"))
                from Moderate import analyze_member_join_action
                analysis = analyze_member_join_action(action, guild_id)
                if not analysis["valid"] or analysis.get("requires_confirmation"):
                    raise ValueError(analysis.get("error") or analysis.get("confirmation") or t("err.panel.invalid_action"))
                action = str(analysis.get("normalized") or action).strip()
            if enabled and guild is not None:
                channel = guild.get_channel(channel_id)
                permissions = channel.permissions_for(guild.me) if channel and guild.me else None
                if (
                    channel is None
                    or permissions is None
                    or not permissions.view_channel
                    or not permissions.send_messages
                    or not permissions.embed_links
                ):
                    raise ValueError(t("err.panel.webverify_alert_channel_permissions"))
            out["relation_blacklist"] = {
                "enabled": enabled,
                "relation_ids": relation_ids,
                "action": action,
                "channel_id": channel_id,
            }
        else:
            out["relation_blacklist"] = {"enabled": False, "relation_ids": [], "action": "", "channel_id": None}
        return out

    return value


# ==================================================================
#  Pre-register settings for all known modules
# ==================================================================

def _register_all():
    """Register settings for every loaded module that uses server config."""

    if "ReportSystem" in modules:
        register_settings("ReportSystem", "檢舉系統", [
            {"display": "檢舉通知頻道", "description": "檢舉訊息將發送到此頻道", "database_key": "REPORT_CHANNEL_ID", "type": "channel", "default": None},
            {"display": "檢舉頻率限制 (秒)", "description": "同一用戶連續檢舉的冷卻時間", **number_setting("REPORT_RATE_LIMIT")},
            {"display": "檢舉成功回覆訊息", "description": "檢舉成功後回覆給檢舉者的訊息", "database_key": "REPORTED_MESSAGE", "type": "string", "default": None, "default_i18n_key": "panel.reportsystem.reported_message.default"},
            {"display": "檢舉頻道提及文字", "description": "發送到檢舉頻道的提及/通知文字", "database_key": "REPORT_MESSAGE", "type": "string", "default": "@Admin"},
            {"display": "檢舉黑名單身分組", "description": "擁有這些身分組的用戶無法檢舉", "database_key": "REPORT_BLACKLIST", "type": "role_list", "default": []},
            {"display": "伺服器規則", "description": "AI 審核使用的伺服器規則 (每行一條)", "database_key": "SERVER_RULES", "type": "text", "default": None},
        ], description="管理檢舉相關設定", icon="📋")

    if "Moderate" in modules:
        moderate = _moderate_module()
        register_settings("Moderate", "管理系統", [
            {"display": "懲處公告頻道", "description": "自動發送懲處公告的頻道", "database_key": "MODERATION_MESSAGE_CHANNEL_ID", "type": "channel", "default": None},
            {
                "display": "懲處公告格式",
                "description": "編輯公告模板、AutoReply Embed 指令與裁判字號格式",
                "database_key": moderate.MODERATION_ANNOUNCEMENT_CONFIG_KEY,
                "type": "moderation_announcement_config",
                "default": moderate.default_moderation_announcement_config(),
            },
        ], description="管理懲處相關設定", icon="🔨")

    if "ModerationNotify" in modules:
        register_settings("ModerationNotify", "懲處通知", [
            {"display": "踢出時通知用戶", "database_key": "notify_user_on_kick", "type": "boolean", "default": True},
            {"display": "封鎖時通知用戶", "database_key": "notify_user_on_ban", "type": "boolean", "default": True},
            {"display": "禁言時通知用戶", "database_key": "notify_user_on_mute", "type": "boolean", "default": True},
            {"display": "用戶申訴頻道", "description": "設定後懲處通知會包含申訴連結", "database_key": "user_appeal_channel", "type": "channel", "default": None},
        ], description="控制懲處時是否通知被處分的用戶", icon="🔔")

    if "DynamicVoice" in modules:
        async def _dv_channel_trigger(gid, value):
            """Set user_limit on the dynamic voice channel when changed via panel."""
            if value is None:
                return
            guild = bot.get_guild(gid)
            if not guild:
                return
            ch = guild.get_channel(int(value))
            if ch:
                play_audio = get_server_config(gid, "dynamic_voice_play_audio", False)
                try:
                    await ch.edit(user_limit=2 if play_audio else 1)
                except Exception as e:
                    log(f"面板觸發: 無法設定頻道 user_limit: {e}", module_name="GuildPanel")

        register_settings("DynamicVoice", "動態語音", [
            {"display": "入口語音頻道", "description": "用戶加入此頻道時自動建立動態頻道", "database_key": "dynamic_voice_channel", "type": "voice_channel", "default": None, "trigger": _dv_channel_trigger},
            {"display": "動態頻道分類", "description": "動態語音頻道所屬的分類", "database_key": "dynamic_voice_channel_category", "type": "category", "default": None},
            {"display": "頻道名稱範本", "description": "使用 {user} 作為用戶名稱佔位符", "database_key": "dynamic_voice_channel_name", "type": "string", "default": None, "default_i18n_key": "panel.dynamicvoice.dynamic_voice_channel_name.default"},
            {"display": "加入時播放音效", "database_key": "dynamic_voice_play_audio", "type": "boolean", "default": False},
            {"display": "黑名單身分組", "description": "擁有這些身分組的用戶無法使用動態語音", "database_key": "dynamic_voice_blacklist_roles", "type": "role_list", "default": []},
        ], description="自動建立/刪除語音頻道", icon="🔊")

    if "dsize" in modules:
        register_settings("dsize", "dsize", [
            {"display": "最大尺寸上限", **number_setting("dsize_max")},
            {"display": "手術成功率 (%)", **number_setting("dsize_surgery_percent")},
            {"display": "手術結果最大值", **number_setting("dsize_surgery_max")},
            {"display": "掉落物品機率 (%)", **number_setting("dsize_drop_item_chance")},
        ], description="dsize 數值設定", icon="📏")

    if "Economy" in modules:
        register_settings("Economy", "經濟系統", [
            {"display": "貨幣名稱", "database_key": "economy_currency_name", "type": "string", "default": None, "default_i18n_key": "panel.economy.economy_currency_name.default"},
            {"display": "允許全域幣流通", "description": "是否允許伺服幣與全域幣互相流通（兌換、全域商店買賣、支票兌現等）", "database_key": "economy_allow_global_flow", "type": "boolean", "default": True},
        ], description="管理伺服器經濟參數", icon="💰")

    if "AutoReply" in modules:
        register_settings("AutoReply", "自動回覆", [
            {"display": "忽略模式", "description": "黑名單: 忽略指定頻道 / 白名單: 只在指定頻道生效", "database_key": "autoreply_ignore_mode", "type": "select", "default": "blacklist",
             "options": [{"label": "黑名單", "value": "blacklist"}, {"label": "白名單", "value": "whitelist"}]},
            {"display": "忽略／僅限頻道", "description": "黑名單時為忽略的頻道，白名單時為僅生效的頻道", "database_key": "autoreply_ignore_channels", "type": "channel_list", "default": []},
            {"display": "設定清單", "description": "新增、編輯或刪除自動回覆規則；觸發與回覆可用逗號分隔多個", "database_key": "autoreplies", "type": "autoreply_list", "default": []},
        ], description="自動回覆基本設定", icon="💬")

    if "AutoModerate" in modules:
        register_settings("AutoModerate", "自動管理", [
            {"display": "自動管理規則", "description": "詐騙陷阱、邀請連結、逃避懲處、標記用戶加入、防突襲、防刷頻、AutoMod 偵測等功能的啟用與參數", "database_key": "automod", "type": "automod_config", "default": {}},
        ], description="自動管理相關設定（含邀請連結偵測）", icon="🛡️")

    if "FixLink" in modules:
        try:
            fixlink = _fixlink_module()
        except Exception as error:
            log(f"無法載入 FixLink 面板 schema: {error}", module_name="GuildPanel")
        else:
            platform_schema = [
                {
                    "name": name,
                    "fixers": list(platform["fixers"]),
                    "default_fixer": platform["default_fixer"],
                }
                for name, platform in fixlink.supported_platforms.items()
            ]
            register_settings("FixLink", "連結修復", [
                {
                    "display": "FixLink 設定",
                    "description": "啟用狀態、追蹤碼移除、Webhook 模式、內建修復服務與自訂平台",
                    "database_key": "fixlink",
                    "type": "fixlink_config",
                    "default": fixlink.DEFAULT_FIXLINK_CONFIG,
                    "platforms": platform_schema,
                    "max_custom_platforms": fixlink.MAX_CUSTOM_PLATFORMS,
                },
            ], description="修復社群平台連結並移除不必要的追蹤參數", icon="🔗")

    if "CustomPrefix" in modules:
        register_settings("CustomPrefix", "自訂前綴", [
            {"display": "指令前綴", "description": "此伺服器專用的指令前綴，留空使用預設", "database_key": "custom_prefix", "type": "string", "default": config("prefix", "!")},
        ], description="自訂此伺服器的指令前綴", icon="⌨️")

    if "dgpa" in modules:
        register_settings("dgpa", "NDS 追蹤", [
            {"display": "NDS 通知頻道", "description": "NDS 追蹤結果發布的頻道", "database_key": "nds_follow_channel_id", "type": "channel", "default": None},
        ], description="NDS 追蹤通知設定", icon="📡")

    if "FakeUser" in modules:
        register_settings("FakeUser", "仿冒用戶", [
            {"display": "仿冒日誌頻道", "description": "仿冒用戶結果發送到此頻道", "database_key": "fake_user_log_channel", "type": "channel", "default": None},
        ], description="仿冒用戶通知", icon="🕵️")

    if "logger" in modules:
        register_settings("logger", "日誌系統", [
            {"display": "日誌頻道", "description": "Bot 日誌輸出的文字頻道", "database_key": "log_channel_id", "type": "channel", "default": None},
        ], description="機器人日誌設定", icon="📝")

    if "MessageImage" in modules:
        register_settings("MessageImage", "留言板", [
            {"display": "留言板頻道", "description": "伺服器留言板功能使用的頻道", "database_key": "guild_board_channel_id", "type": "channel", "default": None},
        ], description="伺服器留言板設定", icon="🖼️")

    if "OXWU" in modules:
        register_settings("OXWU", "地震警報", [
            {"display": "警報通知頻道", "database_key": "oxwu_warning_channel", "type": "channel", "default": None},
            {"display": "警報附加文字", "description": "例如 @everyone", "database_key": "oxwu_warning_channel_text", "type": "string", "default": None},
            {"display": "報告通知頻道", "database_key": "oxwu_report_channel", "type": "channel", "default": None},
            {"display": "報告附加文字", "database_key": "oxwu_report_channel_text", "type": "string", "default": None},
        ], description="地震警報/報告推送設定", icon="🌦️")

    if "ServerWebVerify" in modules:
        register_settings("ServerWebVerify", "網頁驗證", [
            {
                "display": "網頁驗證設定",
                "description": "啟用、CAPTCHA、未驗證角色、自動分配、通知、地區警示與關聯 ID 黑名單",
                "database_key": "webverify_config",
                "type": "webverify_config",
                "default": {},
                "trigger": _webverify_config_trigger,
                "trigger_with_previous": True,
            },
        ], description="伺服器網頁驗證（需先以 /webverify setup 或 quick_setup 初始化）", icon="🌐")

    if "StickyRole" in modules:
        register_settings("StickyRole", "StickyRole", [
            {"display": "啟用角色記憶", "description": "用戶離開後重新加入時自動還原角色", "database_key": "stickyrole_enabled", "type": "boolean", "default": False},
            {"display": "允許記憶的身分組", "description": "只有這些身分組會被記憶並還原", "database_key": "stickyrole_allowed_roles", "type": "role_list", "default": []},
            {"display": "忽略機器人", "database_key": "stickyrole_ignore_bots", "type": "boolean", "default": True},
            {"display": "日誌頻道", "description": "角色還原時發送通知的頻道", "database_key": "stickyrole_log_channel", "type": "channel", "default": None},
        ], description="角色記憶功能設定", icon="📌")

    if "StickyMessage" in modules:
        stickymessage = _stickymessage_module()
        register_settings("StickyMessage", "置底訊息", [
            {
                "display": "置底訊息設定",
                "description": "設定頻道、訊息內容、提及方式與重新置底間隔",
                "database_key": stickymessage.CONFIG_KEY,
                "type": "stickymessage_config",
                "default": stickymessage.DEFAULT_CONFIG,
                "trigger": stickymessage.apply_stickymessage_config,
                "trigger_with_previous": True,
            },
        ], description="在頻道有新對話後，自動把指定訊息重新移到最底部", icon="📌")

    if "AntiBeast" in modules:
        register_settings("AntiBeast", "AntiBeast", [
            {
                "display": "AntiBeast 設定",
                "description": "AutoMod 防大量提及、繞過身分組及連續觸發處置",
                "database_key": "antibeast",
                "type": "antibeast_config",
                "default": {
                    "enabled": False,
                    "bypass_roles": [],
                    "kick": {
                        "enabled": False,
                        "threshold": 2,
                        "time_window": 10,
                        "action": ANTIBEAST_DEFAULT_ACTION,
                        "only_everyone_here": False,
                    },
                },
                "trigger": _apply_antibeast_panel_config,
            },
        ], description="阻擋 everyone/here 與受保護身分組提及", icon="🛡️")

    if "Ticket" in modules:
        register_settings("Ticket", "票口系統", [
            {"display": "啟用票口系統", "database_key": "ticket_enabled", "type": "boolean", "default": False},
            {"display": "面板頻道", "description": "開票按鈕面板所在的頻道（設定後請用 /ticket panel 發布面板）", "database_key": "ticket_panel_channel", "type": "channel", "default": None},
            {"display": "票口模式", "description": "獨立頻道：每張票口建立一個新頻道；私人討論串：在指定頻道下開私人討論串，不佔頻道數量", "database_key": "ticket_mode", "type": "select", "default": "channel",
             "options": [{"label": "獨立頻道", "value": "channel"}, {"label": "私人討論串", "value": "thread"}]},
            {"display": "討論串所在頻道", "description": "討論串模式下私人討論串會開在此頻道，留空則使用面板頻道；開票者與客服都需要能查看此頻道並在討論串中發言", "database_key": "ticket_thread_channel", "type": "channel", "default": None},
            {"display": "討論串模式提及客服", "description": "開票時在討論串中提及客服身分組，把客服成員加入私人討論串（成員過多的身分組 Discord 不會自動加入；擁有「管理討論串」權限者不需提及即可看到）", "database_key": "ticket_thread_mention_staff", "type": "boolean", "default": True},
            {"display": "關閉時封存討論串", "description": "討論串模式關閉票口時封存並鎖定討論串（保留紀錄）；關閉此選項則直接刪除討論串", "database_key": "ticket_thread_archive_on_close", "type": "boolean", "default": True},
            {"display": "票口分類", "description": "頻道模式下，新票口頻道會建立在此分類下", "database_key": "ticket_category", "type": "category", "default": None},
            {"display": "沿用分類權限", "description": "開啟時票口頻道會繼承分類的權限設定並疊加開票者/客服權限；關閉時票口完全私人", "database_key": "ticket_inherit_category_permissions", "type": "boolean", "default": False},
            {"display": "客服身分組", "description": "可查看、認領與關閉票口的身分組", "database_key": "ticket_staff_roles", "type": "role_list", "default": []},
            {"display": "黑名單身分組", "description": "擁有這些身分組的用戶無法開啟票口", "database_key": "ticket_blacklist_roles", "type": "role_list", "default": []},
            {"display": "紀錄頻道", "description": "票口關閉後逐字稿會發送到此頻道", "database_key": "ticket_log_channel", "type": "channel", "default": None},
            {"display": "每人同時開啟上限", "database_key": "ticket_max_per_user", "type": "number", "default": 1, "min": 1, "max": 10},
            {"display": "面板標題", "database_key": "ticket_panel_title", "type": "string", "default": None, "default_i18n_key": "panel.ticket.ticket_panel_title.default"},
            {"display": "面板說明", "database_key": "ticket_panel_description", "type": "text", "default": None, "default_i18n_key": "panel.ticket.ticket_panel_description.default"},
            {"display": "面板顏色", "description": "面板訊息左側的顏色，留空使用預設的藍紫色", "database_key": "ticket_panel_color", "type": "color", "default": None},
            {"display": "面板圖片網址", "description": "顯示在面板 embed 下方的大圖（http/https 網址），留空不顯示", "database_key": "ticket_panel_image", "type": "string", "default": None},
            {"display": "開票歡迎訊息", "description": "可用 {user}、{subject} 佔位符", "database_key": "ticket_welcome_message", "type": "text", "default": None, "default_i18n_key": "panel.ticket.ticket_welcome_message.default"},
            {"display": "頻道名稱範本", "description": "可用 {number}、{user} 佔位符", "database_key": "ticket_name_template", "type": "string", "default": "ticket-{number}"},
            {"display": "開票時顯示表單", "description": "關閉後點擊按鈕會直接開啟票口，不再詢問主題與描述", "database_key": "ticket_modal_enabled", "type": "boolean", "default": True},
            {"display": "表單標題", "description": "開票表單的視窗標題（最多 45 字），可用 {type} 佔位符代表開票類別名稱", "database_key": "ticket_modal_title", "type": "string", "default": None, "default_i18n_key": "ticket.modal.open_title"},
            {"display": "主題欄位名稱", "description": "表單中主題欄位的標題（最多 45 字）", "database_key": "ticket_modal_subject_label", "type": "string", "default": None, "default_i18n_key": "ticket.modal.subject"},
            {"display": "主題欄位提示文字", "description": "主題輸入框內的灰色提示文字（最多 100 字），留空不顯示", "database_key": "ticket_modal_subject_placeholder", "type": "string", "default": None},
            {"display": "主題欄位必填", "database_key": "ticket_modal_subject_required", "type": "boolean", "default": True},
            {"display": "主題最少字數", "description": "主題欄位至少要輸入的字數，0 表示不限制；非必填時仍可留空，大於最多字數時以最多字數為準", "database_key": "ticket_modal_subject_min_length", "type": "number", "default": 0, "min": 0, "max": 1024},
            {"display": "主題最多字數", "description": "主題欄位最多可輸入的字數（1–1024）", "database_key": "ticket_modal_subject_max_length", "type": "number", "default": 100, "min": 1, "max": 1024},
            {"display": "顯示描述欄位", "database_key": "ticket_modal_detail_enabled", "type": "boolean", "default": True},
            {"display": "描述欄位名稱", "description": "表單中描述欄位的標題（最多 45 字）", "database_key": "ticket_modal_detail_label", "type": "string", "default": None, "default_i18n_key": "ticket.modal.detail"},
            {"display": "描述欄位提示文字", "description": "描述輸入框內的灰色提示文字（最多 100 字），留空不顯示", "database_key": "ticket_modal_detail_placeholder", "type": "string", "default": None},
            {"display": "描述欄位必填", "database_key": "ticket_modal_detail_required", "type": "boolean", "default": False},
            {"display": "描述最少字數", "description": "描述欄位至少要輸入的字數，0 表示不限制；非必填時仍可留空，大於最多字數時以最多字數為準", "database_key": "ticket_modal_detail_min_length", "type": "number", "default": 0, "min": 0, "max": 4000},
            {"display": "描述最多字數", "description": "描述欄位最多可輸入的字數（1–4000）", "database_key": "ticket_modal_detail_max_length", "type": "number", "default": 1000, "min": 1, "max": 4000},
        ], description="私人客服票口：開票、認領、關閉與 HTML 逐字稿", icon="🎫")


_register_all()

class GuildPanel(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.command(name=app_commands.locale_str("panel", i18n_key="cmd.guildpanel.panel.name"), description=app_commands.locale_str("Open the server panel", i18n_key="cmd.guildpanel.panel.desc"))
    async def panel(self, interaction: discord.Interaction):
        button = discord.ui.Button(label="打開面板", style=discord.ButtonStyle.link, url=PANEL_AUTH_URL)
        view = discord.ui.View()
        view.add_item(button)
        await interaction.response.send_message("請前往網站面板進行設定：", view=view, ephemeral=True)
    
    @commands.Cog.listener()
    async def on_ready(self):
        log(f"已載入 {len(settings)} 個模組的面板設定 ({sum(len(d['settings']) for d in settings.values())} 項)", module_name="GuildPanel")

asyncio.run(bot.add_cog(GuildPanel(bot)))
