SELECT
    action,
    COUNT(*) AS event_count
FROM app_security.audit_logs
WHERE action LIKE 'AI!_SQL!_%%' ESCAPE '!'
  AND created_at >= %(interval_start)s::timestamptz
  AND created_at < %(interval_end)s::timestamptz
GROUP BY action
ORDER BY action;
