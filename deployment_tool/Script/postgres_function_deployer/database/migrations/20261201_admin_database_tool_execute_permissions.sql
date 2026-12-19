UPDATE app_security.role_menu_permissions AS permission
SET can_view = TRUE,
    can_execute = TRUE
FROM app_security.roles AS role
JOIN app_security.menus AS menu
  ON menu.menu_code IN ('SQL_QUERY_TOOL', 'DATABASE_HEALTH')
WHERE permission.role_id = role.role_id
  AND permission.menu_id = menu.menu_id
  AND role.role_name = 'ADMIN';
