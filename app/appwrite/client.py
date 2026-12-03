"""Общие помощники Appwrite SDK: клиенты, идентификаторы, ошибки.

Модуль намеренно не зависит от ``app.database`` и ``app.services``: его
импортируют и адаптер БД, и Auth/Storage-сервисы, поэтому он находится на
самом нижнем уровне графа зависимостей.

Appwrite 2.7+ перевёл базы на ``tablesdb``. Ключи, выданные на новый проект,
обычно содержат ``tables.*``/``rows.*``/``columns.*`` scopes и не содержат
legacy ``collections.*``/``documents.*``, поэтому ``get_databases`` отдаёт
``TablesDBDatabasesAdapter`` поверх ``TablesDB``. Legacy-вызовы в остальном
коде остаются прежними.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache

from app.config import get_settings

try:
    from appwrite.client import Client
    from appwrite.services.storage import Storage
    from appwrite.services.tables_db import TablesDB
    from appwrite.services.users import Users
except ImportError:  # pragma: no cover - package may be absent in some envs
    Client = None  # type: ignore[assignment]
    TablesDB = None  # type: ignore[assignment]
    Storage = None  # type: ignore[assignment]
    Users = None  # type: ignore[assignment]

from app.appwrite.tables_adapter import TablesDBDatabasesAdapter


class AppwriteNotConfiguredError(RuntimeError):
    pass


def require_sdk() -> None:
    if Client is None:
        raise AppwriteNotConfiguredError(
            "appwrite package is not installed. "
            "Add appwrite to requirements and install it."
        )


@lru_cache
def get_appwrite_client():
    require_sdk()
    settings = get_settings()
    if not settings.appwrite_configured:
        raise AppwriteNotConfiguredError(
            "Appwrite is not configured. "
            "Set APPWRITE_ENDPOINT, APPWRITE_PROJECT_ID, "
            "APPWRITE_API_KEY/APPWRITE_TOKEN."
        )
    client = Client()
    client.set_endpoint(settings.appwrite_endpoint)
    client.set_project(settings.appwrite_project_id)
    client.set_key(settings.appwrite_key)
    return client


def get_databases() -> TablesDBDatabasesAdapter:
    require_sdk()
    return TablesDBDatabasesAdapter(TablesDB(get_appwrite_client()))


def get_storage():
    require_sdk()
    return Storage(get_appwrite_client())


def get_users():
    require_sdk()
    return Users(get_appwrite_client())


def database_id() -> str:
    return get_settings().appwrite_database_id


def bucket_id() -> str:
    return get_settings().appwrite_storage_bucket_id


def storage_file_id(path: str) -> str:
    """Детерминированный Appwrite-safe fileId (ровно 36 символов).

    Один и тот же путь всегда даёт один и тот же объект в бакете. Функция
    живёт на нижнем уровне, чтобы миграция, Storage-адаптер и compat-слой не
    расходились в идентификаторах.
    """
    return ("f_" + hashlib.sha1(path.encode("utf-8")).hexdigest()[:35])[:36]


__all__ = [
    "AppwriteNotConfiguredError",
    "bucket_id",
    "database_id",
    "get_appwrite_client",
    "get_databases",
    "get_storage",
    "get_users",
    "require_sdk",
    "storage_file_id",
]
