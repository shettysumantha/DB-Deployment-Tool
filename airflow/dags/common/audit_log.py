import logging

from common.postgres import fetch_all, fetch_one

_LOGGER = logging.getLogger(__name__)


def summarize_ai_audit_log():
    row = fetch_one("ai_audit_log_summary/summary.sql")
    if row is None:
        raise RuntimeError("The audit summary query returned no row")
    event_count, latest_event_at = row
    summary = {
        "event_count": event_count,
        "latest_event_at": latest_event_at.isoformat() if latest_event_at else None,
    }
    _LOGGER.info(
        "AI SQL audit summary completed: %s events; latest event at %s",
        summary["event_count"],
        summary["latest_event_at"] or "none",
    )
    return summary


def summarize_ai_audit_log_daily(interval_start, interval_end):
    rows = fetch_all(
        "ai_audit_log_daily_summary/daily_summary.sql",
        parameters={
            "interval_start": interval_start,
            "interval_end": interval_end,
        },
    )
    summary = [
        {"action": action, "event_count": event_count}
        for action, event_count in rows
    ]
    _LOGGER.info(
        "AI SQL daily audit summary completed for %s through %s: %s actions",
        interval_start,
        interval_end,
        len(summary),
    )
    return summary
