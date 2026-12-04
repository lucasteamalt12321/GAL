"""Единый набор ошибок бэкенда для сервисных ``except``-кортежей.

Сервисы исторически ловили только ``postgrest.APIError`` и сетевые ошибки.
После cutover на Appwrite те же сценарии бросают ``AppwriteException`` и
``RpcError``; без общего кортежа они превращаются в необработанные 500.
"""

from __future__ import annotations

try:  # pragma: no cover - SDK обязателен в runtime, но тесты могут патчить
    from appwrite.exception import AppwriteException
except ImportError:  # pragma: no cover
    AppwriteException = Exception  # type: ignore[assignment,misc]

from postgrest.exceptions import APIError

from app.services.rpc.runtime import RpcError

BACKEND_ERRORS = (APIError, AppwriteException, RpcError)

__all__ = ["BACKEND_ERRORS", "AppwriteException", "RpcError"]
