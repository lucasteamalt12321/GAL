"""Обратная совместимость: Appwrite-клиенты переехали в :mod:`app.appwrite`.

Раньше модуль жил в ``app.database``, из-за чего ``app.services`` и
``app.database`` образовывали цикл импортов. Оставлен как реэкспорт для
внешних скриптов и тестов, которые ещё используют старый путь.
"""

from app.appwrite.client import (
    AppwriteNotConfiguredError,
    bucket_id,
    database_id,
    get_appwrite_client,
    get_databases,
    get_storage,
    get_users,
    require_sdk,
)

__all__ = [
    "AppwriteNotConfiguredError",
    "bucket_id",
    "database_id",
    "get_appwrite_client",
    "get_databases",
    "get_storage",
    "get_users",
    "require_sdk",
]
