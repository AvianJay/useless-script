"""Setting values shared by the panel, quick setup and consumers."""
import math
import re


# (inclusive minimum, inclusive maximum, reset value)
DSIZE_LIMITS = {
    "dsize_max": (1, 1000, 30),
    "dsize_surgery_percent": (1, 100, 10),
    "dsize_surgery_max": (1, 100, 10),
    "dsize_drop_item_chance": (0, 100, 5),
}
REPORT_RATE_LIMIT_MAX = 2_147_483_647
_LIMITS = {**DSIZE_LIMITS, "REPORT_RATE_LIMIT": (0, REPORT_RATE_LIMIT_MAX, 300)}

MESSAGELESS_ACTION_FEATURES = frozenset({"anti_raid", "automod_detect", "anti_voice_spam", "flagged_user"})
AUTOMOD_LIMITS = {
    ("too_many_h1", "max_length"): (1, 4000, 20),
    ("too_many_emojis", "max_emojis"): (1, 4000, 10),
    ("anti_uispam", "max_count"): (1, 1000, 5),
    ("anti_uispam", "time_window"): (1, 86400, 60),
    ("anti_raid", "max_joins"): (1, 1000, 5),
    ("anti_raid", "time_window"): (1, 86400, 60),
    ("anti_spam", "max_messages"): (1, 1000, 5),
    ("anti_spam", "time_window"): (1, 86400, 30),
    ("anti_spam", "similarity"): (1, 100, 75),
    ("anti_voice_spam", "max_joins"): (1, 50, 5),
    ("anti_voice_spam", "time_window"): (5, 3600, 60),
}


def automod_number(feature, key, raw, *, translate=None) -> int:
    """Fail writes on invalid input, but keep listeners usable with legacy data."""
    bounds = AUTOMOD_LIMITS[feature, key]
    if translate is None:
        return _checked_integer(raw, bounds)
    minimum, maximum, _ = bounds
    setting = {"type": "number", "min": minimum, "max": maximum}
    value = coerce_number(setting, raw, translate)
    if value is None:
        raise ValueError(translate("gettingstarted.err.invalid_integer"))
    return value


def number_setting(key: str) -> dict:
    minimum, maximum, default = _LIMITS[key]
    return {"database_key": key, "type": "number", "default": default, "min": minimum, "max": maximum}


def _parse(value, kind):
    if type(value) not in (int, float, str):
        raise ValueError
    if kind == "number":
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        return int(value)
    result = float(value)
    if not math.isfinite(result):
        raise ValueError
    return result


def _checked_integer(value, bounds):
    minimum, maximum, default = bounds
    try:
        parsed = _parse(value, "number")
    except (ValueError, OverflowError):
        return default
    return parsed if minimum <= parsed <= maximum else default


def dsize_setting(key: str, value) -> int:
    return _checked_integer(value, DSIZE_LIMITS[key])


def normalize_report_rate_limit(value) -> int:
    return _checked_integer(value, _LIMITS["REPORT_RATE_LIMIT"])


def coerce_color(raw, t) -> str | None:
    """Colors are stored as six hex digits; blank means the default. Accepts discord.Colour too."""
    text = "" if raw is None else str(raw).strip().removeprefix("#")
    if not text:
        return None
    if not re.fullmatch(r"[0-9a-fA-F]{6}", text):
        raise ValueError(t("gettingstarted.err.invalid_color"))
    return text.upper()


def color_value(raw) -> int | None:
    """The saved color as a number; None when unset or when old data isn't a valid color."""
    try:
        text = coerce_color(raw, str)
    except ValueError:
        return None
    return int(text, 16) if text else None


def coerce_number(setting, raw, t):
    """Reset blanks to the registered default; reject malformed or out-of-range writes."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = setting.get("default")
        if raw is None:
            return None
    try:
        value = _parse(raw, setting["type"])
    except (ValueError, OverflowError) as error:
        raise ValueError(t("gettingstarted.err.invalid_number")) from error
    minimum, maximum = setting.get("min"), setting.get("max")
    if minimum is not None and value < minimum:
        raise ValueError(t("gettingstarted.err.value_too_small", minimum=minimum))
    if maximum is not None and value > maximum:
        raise ValueError(t("gettingstarted.err.value_too_large", maximum=maximum))
    return value
