"""Appwrite Storage adapter for GAL proofs (Phase 4, без интеграции).

Ограничения контракта:

* bucket приватный: ``signed_url`` возвращает **внутренний путь приложения**
  ``/storage/proofs/<encoded_path>?expires=<unix_ts>``. Подписных токенов и
  прямых view/download URL с API-ключом здесь нет — их выдаёт серверный роут,
  который добавит вызывающий код;
* SDK-методы ``Storage.get_file_view``/``get_file_download`` и прямые URL вида
  ``.../files/<id>/view?project=...`` — только для серверной стороны, никогда не
  отдаются браузеру как публичный адрес;
* ID файла детерминированный: один путь = один объект. Повторная загрузка
  того же пути заменяет объект (409 → delete + create), как в compat-слое;
* path используется как есть (без нормализации): ``a/b`` и ``a//b`` — разные
  объекты; ``expires`` — абсолютный Unix timestamp, а не TTL;
* лимиты размера/типов задаются настройками bucket в Appwrite, здесь не
  проверяются.

Ошибки Appwrite приводятся к ``AppwriteStorageError`` с ``code``/``status``;
404 и 409 имеют отдельные подклассы.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from appwrite.exception import AppwriteException
from appwrite.input_file import InputFile

from app.database.appwrite import AppwriteNotConfiguredError, bucket_id, get_storage

__all__ = [
    "AppwriteStorageConflictError",
    "AppwriteStorageError",
    "AppwriteStorageNotFoundError",
    "download_file",
    "file_id",
    "remove_file",
    "signed_url",
    "upload_file",
]


class AppwriteStorageError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        status: int,
        appwrite_type: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.appwrite_type = appwrite_type


class AppwriteStorageNotFoundError(AppwriteStorageError):
    def __init__(
        self, message: str = "File not found", *, appwrite_type: str | None = None
    ) -> None:
        super().__init__(
            message, code="file_not_found", status=404, appwrite_type=appwrite_type
        )


class AppwriteStorageConflictError(AppwriteStorageError):
    def __init__(
        self, message: str = "File already exists", *, appwrite_type: str | None = None
    ) -> None:
        super().__init__(
            message, code="file_already_exists", status=409, appwrite_type=appwrite_type
        )


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if hasattr(value, "__dict__"):
        return dict(vars(value))
    return {}


def _translate_error(exc: AppwriteException) -> AppwriteStorageError:
    status = int(getattr(exc, "code", 0) or 0)
    error_type = str(getattr(exc, "type", "") or "").lower()
    message = str(getattr(exc, "message", "") or "Appwrite storage error")
    if status == 404 or "not_found" in error_type:
        return AppwriteStorageNotFoundError(message, appwrite_type=error_type)
    if status == 409 or "already_exists" in error_type or "duplicate" in error_type:
        return AppwriteStorageConflictError(message, appwrite_type=error_type)
    return AppwriteStorageError(
        message,
        code=error_type or "appwrite_error",
        status=status,
        appwrite_type=error_type,
    )


def _call[T](fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    try:
        return fn(*args, **kwargs)
    except AppwriteException as exc:
        raise _translate_error(exc) from exc
    except AppwriteNotConfiguredError as exc:
        raise AppwriteStorageError(str(exc), code="not_configured", status=0) from exc


def _storage() -> Any:
    return get_storage()


def file_id(path: str) -> str:
    """Детерминированный ID из path, ровно 36 символов (как compat-слой).

    ``"f_" + sha1(path)[:35]`` даёт 37 символов, поэтому дополнительно
    обрезаем до 36 (лимит Appwrite). Если compat-хелпер возвращает 37 символов,
    интегратор должен обрезать и его: валидный fileId — первые 36 символов.
    """
    return ("f_" + hashlib.sha1(path.encode("utf-8")).hexdigest()[:35])[:36]


def upload_file(
    path: str, content: bytes, content_type: str | None = None
) -> dict[str, Any]:
    """Создаёт/заменяет объект по детерминированному ID; возвращает метаданные."""
    if not path:
        raise AppwriteStorageError(
            "Missing storage path", code="invalid_path", status=400
        )
    target_id = file_id(path)
    source = InputFile.from_bytes(
        content, filename=path.rsplit("/", 1)[-1] or "file", mime_type=content_type
    )
    storage = _storage()
    bucket = bucket_id()
    try:
        created = _call(storage.create_file, bucket, target_id, source)
    except AppwriteStorageConflictError:
        # Один путь = один объект: старая версия удаляется перед повторной
        # загрузкой, иначе детерминированный ID не дать перезаписать.
        _call(storage.delete_file, bucket, target_id)
        created = _call(storage.create_file, bucket, target_id, source)
    data = _as_dict(created)
    return {
        "path": path,
        "file_id": str(data.get("$id") or target_id),
        "size": int(data.get("sizeOriginal") or len(content)),
        "content_type": data.get("mimeType") or content_type,
    }


def remove_file(path: str) -> dict[str, Any]:
    """Удаляет объект; 404 превращается в AppwriteStorageNotFoundError."""
    if not path:
        raise AppwriteStorageError(
            "Missing storage path", code="invalid_path", status=400
        )
    _call(_storage().delete_file, bucket_id(), file_id(path))
    return {"path": path, "removed": True}


def download_file(path: str) -> bytes:
    """Серверная загрузка байтов файла (только на стороне сервера)."""
    if not path:
        raise AppwriteStorageError(
            "Missing storage path", code="invalid_path", status=400
        )
    result = _call(_storage().get_file_download, bucket_id(), file_id(path))
    if isinstance(result, (bytes, bytearray)):
        return bytes(result)
    raise AppwriteStorageError(
        "Unexpected Appwrite download response", code="invalid_response", status=0
    )


def signed_url(path: str, expires_in: int = 3600) -> str:
    """Внутренний путь прокси вместо прямого URL приватного bucket.

    ``expires`` — абсолютный Unix timestamp (сейчас + ``expires_in``). Роут
    ``/storage/proofs/...`` добавляет вызывающий код; он же отвечает за
    авторизацию и за то, что наружу не утекает API-ключ.
    """
    if not path:
        raise AppwriteStorageError(
            "Missing storage path", code="invalid_path", status=400
        )
    if expires_in <= 0:
        raise AppwriteStorageError(
            "expires_in must be positive", code="invalid_expiration", status=400
        )
    encoded = quote(path.lstrip("/"), safe="")
    return f"/storage/proofs/{encoded}?expires={int(time.time()) + int(expires_in)}"
