"""Appwrite client helpers for the self-hosted GAL database migration."""

from __future__ import annotations

from functools import lru_cache

from app.config import get_settings

try:
    from appwrite.client import Client
    from appwrite.services.databases import Databases
    from appwrite.services.storage import Storage
    from appwrite.services.users import Users
except Exception:  # pragma: no cover - package may be absent in some envs
    Client = None  # type: ignore[assignment]
    Databases = None  # type: ignore[assignment]
    Storage = None  # type: ignore[assignment]
    Users = None  # type: ignore[assignment]


class AppwriteNotConfiguredError(RuntimeError):
    pass


def _require_sdk() -> None:
    if Client is None:
        raise AppwriteNotConfiguredError(
            "appwrite package is not installed. Add appwrite to requirements and install it."
        )


@lru_cache
def get_appwrite_client():
    _require_sdk()
    settings = get_settings()
    if not settings.appwrite_configured:
        raise AppwriteNotConfiguredError(
            "Appwrite is not configured. Set APPWRITE_ENDPOINT, APPWRITE_PROJECT_ID, APPWRITE_API_KEY/APPWRITE_TOKEN."
        )
    client = Client()
    client.set_endpoint(settings.appwrite_endpoint)
    client.set_project(settings.appwrite_project_id)
    client.set_key(settings.appwrite_key)
    return client


def get_databases():
    _require_sdk()
    return Databases(get_appwrite_client())


def get_storage():
    _require_sdk()
    return Storage(get_appwrite_client())


def get_users():
    _require_sdk()
    return Users(get_appwrite_client())


def database_id() -> str:
    return get_settings().appwrite_database_id


def bucket_id() -> str:
    return get_settings().appwrite_storage_bucket_id
