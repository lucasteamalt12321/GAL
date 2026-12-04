"""Appwrite Auth adapter with a Supabase-shaped call surface.

Это самодостаточный адаптер ФАЗЫ 4: он ещё не подключён к ``app/services/auth.py``
и не меняет ``app/database/appwrite_compat.py``. Интеграцию (замену заглушек
``_AuthCompat`` и разбор ``res.session``/``res.user``) выполняет вызывающий код.

Контракт сессий:

* ``sign_in_with_password``/``sign_up`` возвращают ``{"user": ..., "session": ...}``;
* ``access_token`` — короткоживущий Appwrite JWT (15 минут), выпущенный через
  Admin API ``Users.create_jwt`` для созданной сессии;
* ``refresh_token`` — строка ``userId:sessionId``; Appwrite 2.7 при входе по
  email/паролю не отдаёт session secret, а работает с cookie-сессией, поэтому
  сервер хранит идентификаторы сессии и выпускает новый JWT через admin API;
* ``refresh_session`` проверяет, что сессия ещё активна, и выпускает новый JWT;
* ``get_user`` принимает JWT; для него выставляются ``x-appwrite-jwt`` и
  ``x-appwrite-session``, чтобы запрос работал и с Account, и с compat-клиентом.

Общий пароль мигрируемых пользователей в модуль не вшит: его передаёт
вызывающий код аргументом ``password`` в ``sign_in_with_password``, ``sign_up``,
``create_user`` или ``update_user_by_id``.

Все ошибки SDK приводятся к ``AppwriteAuthError`` с атрибутами ``code`` и
``status``; коды выбраны совместимыми с ``auth.friendly_auth_error``.
"""

from __future__ import annotations

import copy
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from appwrite.exception import AppwriteException
from appwrite.id import ID
from appwrite.query import Query
from appwrite.services.account import Account
from appwrite.services.users import Users

from app.database.appwrite import AppwriteNotConfiguredError, get_appwrite_client

JWT_TTL_SECONDS = 15 * 60
SESSION_TTL_SECONDS = 365 * 24 * 60 * 60

__all__ = [
    "JWT_TTL_SECONDS",
    "SESSION_TTL_SECONDS",
    "AppwriteAuthError",
    "AppwriteAuthInvalidCredentialsError",
    "AppwriteAuthNotConfiguredError",
    "AppwriteAuthRateLimitError",
    "AppwriteAuthUserExistsError",
    "AppwriteAuthUserNotFoundError",
    "AppwriteAuthValidationError",
    "create_user",
    "get_user",
    "get_user_by_id",
    "has_password",
    "list_users",
    "refresh_session",
    "reset_password_for_email",
    "sign_in_with_password",
    "sign_out",
    "sign_up",
    "update_password",
    "update_recovery",
    "update_user_by_id",
]


class AppwriteAuthError(RuntimeError):
    """Ошибка Appwrite Auth с полями для ``auth.friendly_auth_error``."""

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


class AppwriteAuthNotConfiguredError(AppwriteAuthError):
    def __init__(self, message: str = "Appwrite auth is not configured") -> None:
        super().__init__(message, code="not_configured", status=0)


class AppwriteAuthInvalidCredentialsError(AppwriteAuthError):
    def __init__(
        self,
        message: str = "Invalid email or password",
        *,
        appwrite_type: str | None = None,
    ) -> None:
        super().__init__(
            message,
            code="invalid_credentials",
            status=401,
            appwrite_type=appwrite_type,
        )


class AppwriteAuthRateLimitError(AppwriteAuthError):
    def __init__(
        self,
        message: str = "Too many attempts",
        *,
        status: int = 429,
        appwrite_type: str | None = None,
    ) -> None:
        super().__init__(
            message,
            code="over_request_rate_limit",
            status=status,
            appwrite_type=appwrite_type,
        )


class AppwriteAuthUserExistsError(AppwriteAuthError):
    def __init__(
        self,
        message: str = "User already exists",
        *,
        appwrite_type: str | None = None,
    ) -> None:
        super().__init__(
            message, code="email_exists", status=409, appwrite_type=appwrite_type
        )


class AppwriteAuthUserNotFoundError(AppwriteAuthError):
    def __init__(
        self,
        message: str = "User not found",
        *,
        appwrite_type: str | None = None,
    ) -> None:
        super().__init__(
            message, code="user_not_found", status=404, appwrite_type=appwrite_type
        )


class AppwriteAuthValidationError(AppwriteAuthError):
    def __init__(
        self,
        message: str = "Invalid auth arguments",
        *,
        appwrite_type: str | None = None,
    ) -> None:
        super().__init__(
            message, code="validation_failed", status=400, appwrite_type=appwrite_type
        )


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if hasattr(value, "__dict__"):
        return dict(vars(value))
    return {}


def _get(data: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if data.get(key) is not None:
            return data[key]
    return default


def _translate_error(exc: AppwriteException) -> AppwriteAuthError:
    """Приводит AppwriteException к коду, понятному friendly-маппингу.auth."""
    status = int(getattr(exc, "code", 0) or 0)
    error_type = str(getattr(exc, "type", "") or "").lower()
    message = str(getattr(exc, "message", "") or "Appwrite auth error")

    if "rate_limit" in error_type or "too_many_requests" in error_type or status == 429:
        return AppwriteAuthRateLimitError(
            message, status=status, appwrite_type=error_type
        )
    if (
        "invalid_credentials" in error_type
        or "password_mismatch" in error_type
        or "invalid_login" in error_type
    ):
        return AppwriteAuthInvalidCredentialsError(message, appwrite_type=error_type)
    if "email_exists" in error_type or "user_exists" in error_type:
        return AppwriteAuthUserExistsError(message, appwrite_type=error_type)
    if "not_found" in error_type or status == 404:
        return AppwriteAuthUserNotFoundError(message, appwrite_type=error_type)
    if "weak_password" in error_type or "password_short" in error_type:
        return AppwriteAuthError(
            message, code="weak_password", status=400, appwrite_type=error_type
        )
    if "email_not_verified" in error_type or "email_not_confirmed" in error_type:
        return AppwriteAuthError(
            message, code="email_not_confirmed", status=403, appwrite_type=error_type
        )
    if "token" in error_type or "jwt" in error_type or "session" in error_type:
        return AppwriteAuthError(
            message, code="invalid_token", status=401, appwrite_type=error_type
        )
    if status >= 500:
        return AppwriteAuthError(
            message, code="service_unavailable", status=status, appwrite_type=error_type
        )
    if status == 401:
        return AppwriteAuthInvalidCredentialsError(message, appwrite_type=error_type)
    if status in (400, 409, 422) or "argument_invalid" in error_type:
        return AppwriteAuthValidationError(message, appwrite_type=error_type)
    return AppwriteAuthError(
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


def _client() -> Any:
    try:
        return get_appwrite_client()
    except AppwriteNotConfiguredError as exc:
        raise AppwriteAuthNotConfiguredError(str(exc)) from exc


def _public_client(session: str | None = None) -> Any:
    """Копия базового клиента без API-ключа (Account-эндпоинты требуют сессию).

    ``get_appwrite_client()`` кэшируется, поэтому мутировать его ``set_session``
    небезопасно: сессия одного запроса утекла бы в другой. Копируем клиента и
    переопределяем копию заголовков.
    """
    base = _client()
    client = copy.copy(base)
    headers = dict(getattr(base, "_global_headers", {}) or {})
    headers.pop("x-appwrite-key", None)
    client._global_headers = headers  # type: ignore[attr-defined]
    if session:
        client.set_session(session)
        if _looks_like_jwt(session) and hasattr(client, "set_jwt"):
            # access_token — короткоживущий JWT из Users.create_jwt.
            client.set_jwt(session)
    return client


def _looks_like_jwt(token: str) -> bool:
    parts = (token or "").split(".")
    return len(parts) == 3 and all(parts)


def _account(session: str | None = None) -> Account:
    return Account(_public_client(session))


def _users() -> Users:
    return Users(_client())


def _normalize_user(value: Any) -> dict[str, Any]:
    """Supabase-подобная форма пользователя из ответа Users/Account."""
    raw = _as_dict(value)
    uid = str(_get(raw, "$id", "id", "userId", default="") or "")
    prefs = _get(raw, "prefs", "user_metadata", default={}) or {}
    app_keys = (
        "emailVerification",
        "phoneVerification",
        "status",
        "labels",
        "registration",
        "passwordUpdate",
    )
    app_metadata = {key: raw[key] for key in app_keys if key in raw}
    return {
        "id": uid,
        "user_id": uid,
        "email": _get(raw, "email"),
        "phone": _get(raw, "phone"),
        "app_metadata": app_metadata,
        "user_metadata": _as_dict(prefs),
        "created_at": _get(raw, "$createdAt", "createdAt", "created_at"),
    }


def _expires_in(data: dict[str, Any], default: int) -> int:
    expire = _get(data, "expire", "expiresAt")
    if isinstance(expire, (int, float)) and not isinstance(expire, bool):
        return max(0, int(expire - time.time()))
    if isinstance(expire, str):
        try:
            moment = datetime.fromisoformat(expire)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            return max(0, int((moment - datetime.now(UTC)).total_seconds()))
        except ValueError:
            return default
    return default


def _session_result(
    session_raw: Any,
    user: dict[str, Any],
    *,
    access_token: str | None = None,
    refresh_token: str | None = None,
    default_expires_in: int,
) -> dict[str, Any]:
    session = _as_dict(session_raw)
    secret = access_token or _get(session, "secret", "token")
    if not secret:
        raise AppwriteAuthError(
            "Appwrite did not return a session secret",
            code="session_missing",
            status=0,
        )
    return {
        "user": user,
        "session": {
            "access_token": str(secret),
            "refresh_token": str(refresh_token or secret),
            "expires_in": _expires_in(session, default_expires_in),
        },
    }


def _name_from(metadata: dict[str, Any] | None) -> str | None:
    if not metadata:
        return None
    value = _get(metadata, "name", "display_name", "username")
    return str(value) if value else None


def get_user(jwt: str) -> dict[str, Any]:
    """Проверяет токен через ``Account.get`` и возвращает Supabase-подобного юзера."""
    if not jwt:
        raise AppwriteAuthValidationError("Missing session token")
    return _normalize_user(_call(_account(jwt).get))


def delete_user_by_id(uid: str) -> None:
    """Удалить auth-пользователя (компенсация неудачной регистрации)."""
    if not uid:
        return
    _call(_users().delete, uid)


def get_user_by_id(uid: str) -> dict[str, Any]:
    """Admin API ``Users.get`` по id пользователя Appwrite."""
    if not uid:
        raise AppwriteAuthValidationError("Missing user id")
    return _normalize_user(_call(_users().get, uid))


def has_password(uid: str) -> bool:
    """True, если у пользователя Appwrite установлен непустой пароль.

    ``Users.get`` отдаёт поле ``password`` только административному ключу:
    ``None``/пустая строка означают отсутствие входа по паролю, хеш — что
    пароль задан. На этом основана страница первичной установки пароля.
    """
    if not uid:
        raise AppwriteAuthValidationError("Missing user id")
    raw = _as_dict(_call(_users().get, uid))
    return bool(raw.get("password"))


def _create_jwt(uid: str, session_id: str | None = None) -> str:
    """Create a short-lived Appwrite JWT for an already authenticated user."""
    payload = _as_dict(_call(_users().create_jwt, uid, session_id=session_id or None))
    jwt = _get(payload, "jwt", "token", "secret")
    if not jwt:
        raise AppwriteAuthError(
            "Appwrite did not return a JWT", code="session_missing", status=0
        )
    return str(jwt)


def sign_in_with_password(email: str, password: str) -> dict[str, Any]:
    """Вход по email/паролю; пароль передаётся вызывающим кодом явно.

    Appwrite 2.7 returns an empty session ``secret``; browser sessions are
    cookie-based. The server therefore keeps the session id for refresh and
    issues a normal Appwrite JWT through the admin Users API for API calls.
    """
    if not email or not password:
        raise AppwriteAuthValidationError("Email and password are required")
    account = _account()
    session = _as_dict(_call(account.create_email_password_session, email, password))
    uid = str(_get(session, "userId", "user_id", default="") or "")
    session_id = str(_get(session, "$id", "id", default="") or "")
    if not uid or not session_id:
        raise AppwriteAuthError(
            "Appwrite did not return a usable session",
            code="session_missing",
            status=0,
        )
    return {
        "user": get_user_by_id(uid),
        "session": {
            "access_token": _create_jwt(uid, session_id),
            "refresh_token": f"{uid}:{session_id}",
            "expires_in": JWT_TTL_SECONDS,
        },
    }


def sign_up(
    email: str, password: str, metadata: dict[str, Any] | None = None
) -> dict[str, Any]:
    """``Account.create`` + сессия; профиль GAL создаёт отдельный сервис."""
    if not email or not password:
        raise AppwriteAuthValidationError("Email and password are required")
    account = _account()
    created = _as_dict(
        _call(account.create, ID.unique(), email, password, _name_from(metadata))
    )
    uid = str(_get(created, "$id", "id", "") or "")
    if uid and metadata:
        _call(_users().update_prefs, uid, prefs=dict(metadata))
    return sign_in_with_password(email, password)


def sign_out(jwt: str) -> dict[str, bool]:
    """Закрывает сессии текущего пользователя (``Account.delete_sessions``)."""
    if not jwt:
        raise AppwriteAuthValidationError("Missing session token")
    _call(_account(jwt).delete_sessions)
    return {"signed_out": True}


def refresh_session(refresh_token: str) -> dict[str, Any]:
    """Обновляет короткоживущий JWT по серверной сессии Appwrite.

    ``refresh_token`` имеет форму ``userId:sessionId``. Сессия проверяется
    через Admin API (удалённая сессия не должна продлеваться), затем для неё
    выпускается новый JWT.
    """
    if not refresh_token:
        raise AppwriteAuthValidationError("Missing refresh token")
    uid, separator, session_id = refresh_token.partition(":")
    if not separator or not uid or not session_id:
        raise AppwriteAuthValidationError("Malformed refresh token")
    listed = _as_dict(_call(_users().list_sessions, uid))
    active = {
        str(_get(item, "$id", "id", default="") or "")
        for item in (listed.get("sessions") or [])
    }
    if session_id not in active:
        raise AppwriteAuthError(
            "Session is no longer active", code="invalid_token", status=401
        )
    return {
        "user": get_user_by_id(uid),
        "session": {
            "access_token": _create_jwt(uid, session_id),
            "refresh_token": refresh_token,
            "expires_in": JWT_TTL_SECONDS,
        },
    }


def reset_password_for_email(email: str, redirect_url: str) -> dict[str, Any]:
    """``Account.create_recovery``: письмо со ссылкой на сброс пароля."""
    if not email or not redirect_url:
        raise AppwriteAuthValidationError("Email and redirect URL are required")
    _call(_account().create_recovery, email, redirect_url)
    return {"sent": True, "email": email}


def update_password(jwt: str, new_password: str) -> dict[str, Any]:
    """Меняет пароль от имени текущей сессии; возвращает обновлённого юзера."""
    if not jwt or not new_password:
        raise AppwriteAuthValidationError("Session token and new password are required")
    return _normalize_user(_call(_account(jwt).update_password, new_password))


def update_recovery(user_id: str, secret: str, password: str) -> dict[str, Any]:
    """Завершает сброс пароля по ``userId``/``secret`` из письма Appwrite."""
    if not user_id or not secret or not password:
        raise AppwriteAuthValidationError(
            "User ID, recovery secret and password are required"
        )
    account = _account()
    result = _as_dict(_call(account.update_recovery, user_id, secret, password))
    return {
        "user_id": str(_get(result, "userId", "userId", default=user_id) or user_id),
        "updated": bool(result),
    }


_USERS_PAGE_SIZE = 100


def list_users(page: int = 1, per_page: int = 100) -> dict[str, Any]:
    """``Users.list`` c ``total`` и пагинацией (``page`` — с единицы).

    Appwrite limits one ``Users.list`` response to 100 users and rejects an
    explicit ``total`` flag in SDK 13.6 + server 2.7 (the bool is sent as
    ``True``/``False``). Bigger Supabase-shaped pages are assembled from
    several 100-user calls; ``total`` is returned by the server by default.
    """
    if page < 1 or not 1 <= per_page <= 1000:
        raise AppwriteAuthValidationError("Invalid pagination arguments")
    start = (page - 1) * per_page
    chunk_size = min(_USERS_PAGE_SIZE, per_page)
    first_chunk, skip = divmod(start, chunk_size)
    users: list[dict[str, Any]] = []
    total: int | None = None
    remaining = per_page
    chunk = first_chunk
    service = _users()

    while remaining > 0:
        queries = [
            Query.offset(chunk * chunk_size),
            Query.limit(chunk_size),
        ]
        result = _as_dict(_call(service.list, queries=queries))
        if total is None:
            try:
                total = int(result.get("total", 0))
            except (TypeError, ValueError):
                total = 0
        batch = [_normalize_user(item) for item in (result.get("users") or [])]
        raw_len = len(batch)
        if skip:
            batch = batch[skip:]
            skip = 0
        take = batch[:remaining]
        users.extend(take)
        remaining -= len(take)
        if raw_len < chunk_size:
            break
        chunk += 1

    return {"total": total or len(users), "users": users}


def create_user(
    email: str, password: str, metadata: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Создаёт пользователя через Users API; пароль задаётся аргументом."""
    if not email or not password:
        raise AppwriteAuthValidationError("Email and password are required")
    users = _users()
    uid = ID.unique()
    created = _as_dict(
        _call(
            users.create, uid, email=email, password=password, name=_name_from(metadata)
        )
    )
    created_id = str(_get(created, "$id", "id", default=uid) or uid)
    if metadata:
        _call(users.update_prefs, created_id, prefs=dict(metadata))
    return get_user_by_id(created_id)


_UPDATE_METHODS = {
    "email": "update_email",
    "name": "update_name",
    "phone": "update_phone",
    "password": "update_password",
    "email_verification": "update_email_verification",
    "phone_verification": "update_phone_verification",
    "status": "update_status",
    "labels": "update_labels",
    "email_confirm": "update_email_verification",
}
_PREF_KEYS = ("prefs", "user_metadata", "app_metadata")


def update_user_by_id(uid: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Точечное обновление пользователя через Users API.

    Поддерживаются ``email``, ``name``, ``phone``, ``password``,
    ``email_verification``/``email_confirm``, ``phone_verification``, ``status``,
    ``labels`` и ``prefs``/``user_metadata``/``app_metadata``. Неизвестные ключи
    отклоняются, чтобы опечатка не выглядела как успешное обновление.
    """
    if not uid:
        raise AppwriteAuthValidationError("Missing user id")
    payload = dict(fields or {})
    unknown = set(payload) - set(_UPDATE_METHODS) - set(_PREF_KEYS)
    if unknown:
        raise AppwriteAuthValidationError(
            f"Unsupported user fields: {', '.join(sorted(unknown))}"
        )
    users = _users()
    for key, method_name in _UPDATE_METHODS.items():
        if key in payload:
            _call(getattr(users, method_name), uid, payload[key])
    prefs = {value: payload[value] for value in _PREF_KEYS if value in payload}
    if prefs:
        merged: dict[str, Any] = {}
        for value in prefs.values():
            if isinstance(value, dict):
                merged.update(value)
        _call(users.update_prefs, uid, prefs=merged)
    return get_user_by_id(uid)
