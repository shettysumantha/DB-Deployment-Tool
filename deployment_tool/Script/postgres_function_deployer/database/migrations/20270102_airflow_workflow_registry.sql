CREATE TABLE IF NOT EXISTS app_security.airflow_dag_registry (
    dag_id VARCHAR(250) PRIMARY KEY
        CHECK (dag_id ~ '^[A-Za-z0-9_.-]{1,250}$'),
    display_name VARCHAR(250) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_by BIGINT REFERENCES app_security.users(user_id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO app_security.airflow_dag_registry
    (dag_id, display_name, description)
VALUES
    (
        'ai_audit_log_summary',
        'AI audit log summary',
        'On-demand aggregate of AI SQL audit events.'
    ),
    (
        'ai_audit_log_daily_summary',
        'AI audit log daily summary',
        'Daily aggregate of AI SQL audit events by action.'
    ),
    (
        'user_details_etl',
        'User details ETL',
        'Incrementally syncs changed user fields into ETL tables.'
    )
ON CONFLICT (dag_id) DO NOTHING;

INSERT INTO app_security.menus
    (menu_name, menu_code, menu_type, menu_classification, route_path, icon, display_order)
VALUES
    ('Airflow', 'AIRFLOW', 'INTERNAL', 'NON_CONFIGURATION', '/airflow', 'history', 7)
ON CONFLICT (menu_code) DO NOTHING;

INSERT INTO app_security.role_menu_permissions
    (role_id, menu_id, can_view, can_create, can_edit, can_delete, can_execute)
SELECT
    r.role_id,
    menu.menu_id,
    r.role_name = 'ADMIN'
        OR EXISTS (
            SELECT 1
            FROM app_security.role_menu_permissions AS existing_permission
            JOIN app_security.menus AS existing_menu
              ON existing_menu.menu_id = existing_permission.menu_id
            WHERE existing_permission.role_id = r.role_id
              AND existing_permission.can_execute
              AND existing_menu.menu_code IN ('SQL_QUERY_TOOL', 'DATABASE_HEALTH')
        ),
    r.role_name = 'ADMIN',
    r.role_name = 'ADMIN',
    r.role_name = 'ADMIN',
    r.role_name = 'ADMIN'
        OR EXISTS (
            SELECT 1
            FROM app_security.role_menu_permissions AS existing_permission
            JOIN app_security.menus AS existing_menu
              ON existing_menu.menu_id = existing_permission.menu_id
            WHERE existing_permission.role_id = r.role_id
              AND existing_permission.can_execute
              AND existing_menu.menu_code IN ('SQL_QUERY_TOOL', 'DATABASE_HEALTH')
        )
FROM app_security.roles AS r
CROSS JOIN app_security.menus AS menu
WHERE menu.menu_code = 'AIRFLOW'
ON CONFLICT (role_id, menu_id) DO NOTHING;

INSERT INTO app_security.user_menu_access (user_id, menu_id)
SELECT DISTINCT user_access.user_id, airflow_menu.menu_id
FROM app_security.user_menu_access AS user_access
JOIN app_security.menus AS previous_menu
  ON previous_menu.menu_id = user_access.menu_id
 AND previous_menu.menu_code IN ('SQL_QUERY_TOOL', 'DATABASE_HEALTH')
JOIN app_security.role_menu_permissions AS previous_permission
  ON previous_permission.menu_id = previous_menu.menu_id
 AND previous_permission.can_execute
JOIN app_security.user_roles AS user_role
  ON user_role.user_id = user_access.user_id
 AND user_role.role_id = previous_permission.role_id
JOIN app_security.roles AS role
  ON role.role_id = user_role.role_id
 AND role.is_active
CROSS JOIN app_security.menus AS airflow_menu
WHERE airflow_menu.menu_code = 'AIRFLOW'
ON CONFLICT (user_id, menu_id) DO NOTHING;
