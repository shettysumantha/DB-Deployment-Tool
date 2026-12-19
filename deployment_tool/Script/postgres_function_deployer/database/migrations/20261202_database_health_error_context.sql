-- Associate application-observed database failures with their saved connection.
ALTER TABLE public.tbl_errorlogs
    ADD COLUMN IF NOT EXISTS database_connection_id BIGINT;

ALTER TABLE public.tbl_errorlogs
    ADD COLUMN IF NOT EXISTS database_name VARCHAR(255);

ALTER TABLE public.tbl_errorlogs
    ADD COLUMN IF NOT EXISTS database_host VARCHAR(255);

CREATE INDEX IF NOT EXISTS ix_tbl_errorlogs_database_connection_id
    ON public.tbl_errorlogs(database_connection_id, logged_at DESC);
