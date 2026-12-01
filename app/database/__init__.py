"""Database backends and clients."""

from app.database.appwrite import (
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
