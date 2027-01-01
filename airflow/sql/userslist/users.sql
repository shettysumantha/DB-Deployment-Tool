SELECT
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
FROM app_security.users
ORDER BY user_id;
