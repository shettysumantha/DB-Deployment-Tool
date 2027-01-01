CREATE TABLE IF NOT EXISTS public.etl_user (
    user_id BIGINT PRIMARY KEY,
    username VARCHAR(100) NOT NULL,
    email VARCHAR(255),
    full_name VARCHAR(150),
    is_active BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    last_login_at TIMESTAMPTZ,
    module_access_configured BOOLEAN NOT NULL,
    must_change_password BOOLEAN NOT NULL,
    session_version INTEGER NOT NULL,
    is_admin BOOLEAN NOT NULL
);

CREATE TABLE IF NOT EXISTS public.etl_user_flag (
    user_id BIGINT PRIMARY KEY,
    flag BOOLEAN NOT NULL DEFAULT FALSE,
    pushed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_etl_user_flag_pending
    ON public.etl_user_flag (user_id)
    WHERE flag = FALSE;

CREATE TABLE IF NOT EXISTS public.etl_user_stage (
    run_id TEXT NOT NULL,
    user_id BIGINT NOT NULL,
    username VARCHAR(100) NOT NULL,
    email VARCHAR(255),
    full_name VARCHAR(150),
    is_active BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    last_login_at TIMESTAMPTZ,
    module_access_configured BOOLEAN NOT NULL,
    must_change_password BOOLEAN NOT NULL,
    session_version INTEGER NOT NULL,
    is_admin BOOLEAN NOT NULL,
    staged_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, user_id)
);
