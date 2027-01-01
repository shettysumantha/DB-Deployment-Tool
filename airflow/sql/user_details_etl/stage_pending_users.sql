INSERT INTO public.etl_user_stage (
    run_id,
    user_id,
    username,
    email,
    full_name,
    is_active,
    created_at,
    updated_at,
    last_login_at,
    module_access_configured,
    must_change_password,
    session_version,
    is_admin
)
SELECT
    %(run_id)s,
    source.user_id,
    source.username,
    source.email,
    source.full_name,
    source.is_active,
    source.created_at,
    source.updated_at,
    source.last_login_at,
    source.module_access_configured,
    source.must_change_password,
    source.session_version,
    source.is_admin
FROM app_security.users AS source
JOIN public.etl_user_flag AS control
    ON control.user_id = source.user_id
WHERE control.flag = FALSE
ORDER BY source.user_id;
