"""Consistent attempt counts for the website, presence and bot info."""


def command_attempt_count(get_global_config) -> int:
    # The existing prefix usage counter is incremented on dispatch (including
    # failures). App usage is incremented only on completion. Keep both storage
    # conventions so old records don't need to be rewritten.
    return sum(
        sum((get_global_config(key, {}) or {}).values())
        for key in ("command_usage_stats", "app_command_usage_stats", "app_command_error_stats")
    )
