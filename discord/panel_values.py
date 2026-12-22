"""Numeric setting boundaries shared by the panel, quick setup and consumers."""
import math


# (inclusive minimum, inclusive maximum, reset value)
DSIZE_LIMITS = {
    "dsize_max": (1, 1000, 30),
    "dsize_surgery_percent": (1, 100, 10),
    "dsize_surgery_max": (1, 100, 10),
    "dsize_drop_item_chance": (0, 100, 5),
}
REPORT_RATE_LIMIT_MAX = 2_147_483_647
_LIMITS = {**DSIZE_LIMITS, "REPORT_RATE_LIMIT": (0, REPORT_RATE_LIMIT_MAX, 300)}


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
