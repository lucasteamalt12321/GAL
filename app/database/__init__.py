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
from app.database.appwrite_compat import (
    AppwriteCompatClient,
    ExecResult,
    new_appwrite_compat_client,
)

__all__ = [
    "AppwriteCompatClient",
    "AppwriteNotConfiguredError",
    "ExecResult",
    "bucket_id",
    "database_id",
    "get_appwrite_client",
    "get_databases",
    "get_storage",
    "get_users",
    "new_appwrite_compat_client",
]
