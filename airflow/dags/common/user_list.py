import logging
from typing import Any

from common.postgres import fetch_all

_LOGGER = logging.getLogger(__name__)
_USER_COLUMNS = (
    "user_id",
    "username",
    "email",
    "full_name",
    "is_active",
    "created_at",
    "updated_at",
    "last_login_at",
    "module_access_configured",
    "must_change_password",
    "session_version",
    "is_admin",
)


def users_list() -> list[dict[str, Any]]:
    rows = fetch_all("userslist/users.sql")
    users = [
        dict(zip(_USER_COLUMNS, row, strict=True))
        for row in rows
    ]
    _LOGGER.info("Retrieved %d user records", len(users))
    return users