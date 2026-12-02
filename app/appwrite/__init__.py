"""Низкоуровневые клиенты Appwrite, не зависящие от слоя БД."""

from app.appwrite.client import (
    AppwriteNotConfiguredError,
    bucket_id,
    database_id,
    get_appwrite_client,
    get_databases,
    get_storage,
    get_users,
)

__all__ = [
    "AppwriteNotConfiguredError",
    "bucket_id",
    "database_id",
    "get_appwrite_client",
    "get_databases",
    "get_storage",
    "get_users",
]
