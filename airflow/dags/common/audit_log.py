import logging
from pathlib import Path

from airflow.providers.postgres.hooks.postgres import PostgresHook


_LOGGER = logging.getLogger(__name__)
_POSTGRES_CONNECTION_ID = "dba_platform_readonly"
_SQL_DIR = Path(__file__).resolve().parents[2] / "sql"


def _read_query(filename):
    return (_SQL_DIR / filename).read_text(encoding="utf-8")


def summarize_ai_audit_log():
    row = PostgresHook(postgres_conn_id=_POSTGRES_CONNECTION_ID).get_first(
        _read_query("ai_audit_log_summary.sql")
    )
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
    rows = PostgresHook(postgres_conn_id=_POSTGRES_CONNECTION_ID).get_records(
        _read_query("ai_audit_log_daily_summary.sql"),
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
