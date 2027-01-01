SELECT
    COUNT(*) AS event_count,
    MAX(created_at) AS latest_event_at
FROM app_security.audit_logs
WHERE action LIKE 'AI!_SQL!_%' ESCAPE '!';
