"""Supabase-py совместимый адаптер поверх Appwrite Databases.

Слой используется во время перехода GAL с Supabase на self-hosted Appwrite:
сервисы продолжают вызывать ``client.table(...).select(...)`` / ``.rpc()`` /
``.storage.from_()`` / ``.auth``, а адаптер переводит эти вызовы в SDK Appwrite.

Ограничения:
* Appwrite не имеет SQL-транзакций и RLS — права проверяются серверным кодом;
* SQL-RPC и триггеры перенесены в :mod:`app.services.rpc`;
* вьюха ``public_achievements`` материализуется в Python по правилам миграции 027;
* ``ilike`` и some-фильтры применяются на клиенте (данные GAL небольшие).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.config import get_settings
from app.database.appwrite import (
    bucket_id,
    database_id,
    get_appwrite_client,
    get_databases,
)
from app.database.results import ExecResult

logger = logging.getLogger(__name__)

try:
    from appwrite.exception import AppwriteException
    from appwrite.id import ID
    from appwrite.input_file import InputFile
    from appwrite.query import Query
except ImportError:  # pragma: no cover - SDK может отсутствовать в окружении
    AppwriteException = Exception  # type: ignore[assignment,misc]
    ID = None  # type: ignore[assignment]
    InputFile = None  # type: ignore[assignment]
    Query = None  # type: ignore[assignment]

__all__ = [
    "AppwriteCompatClient",
    "ExecResult",
    "file_id_for_path",
    "new_appwrite_compat_client",
]


VIEW_NAME = "public_achievements"
COUNTER_COLLECTION = "id_counters"

# Коллекции, где Appwrite document-id берётся не из числового ``id``.
_DOC_ID_FIELDS = {
    "achievement_temporary_ratings": "achievement_id",
    "oauth_codes": "code_hash",
    "oauth_tokens": "token_hash",
}
# Размер чанка при локальной обработке вьюхи/неподдержанных фильтров.
_CLIENT_SIDE_BATCH = 500

_RELATION_RE = re.compile(
    r"(?:(?P<alias>[A-Za-z_]\w*)\s*:\s*)?"
    r"(?P<table>[A-Za-z_]\w*)"
    r"(?:\s*!\s*[^(),]+)?"
    r"\s*\((?P<cols>[^)]*)\)"
)
_NULL_LIKE = frozenset({"null", "none", ""})


def _is_conflict(exc: Exception) -> bool:
    """Похоже ли исключение Appwrite на конфликт уже существующего id."""
    code = getattr(exc, "code", None)
    if code == 409:
        return True
    return "already exists" in str(exc).lower()


def _like_regex(pattern: str) -> re.Pattern[str]:
    """Скомпилировать SQL LIKE-шаблон (с ESCAPE '\\') в регулярное выражение."""
    out: list[str] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\" and index + 1 < len(pattern):
            out.append(re.escape(pattern[index + 1]))
            index += 2
            continue
        if char == "%":
            out.append(".*")
        elif char == "_":
            out.append(".")
        else:
            out.append(re.escape(char))
        index += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL | re.IGNORECASE)


# (коллекция, поле ребёнка, поле родителя, список)
_RELATIONS: dict[str, tuple[str, str, str, bool]] = {
    "category": ("categories", "id", "category_id", False),
    "creator": ("profiles", "id", "creator_id", False),
    "user": ("profiles", "id", "user_id", False),
    "applicant": ("profiles", "id", "applicant_id", False),
    "moderator": ("profiles", "id", "moderator_id", False),
    "evaluator": ("profiles", "id", "evaluator_id", False),
    "achievement": ("achievements", "id", "achievement_id", False),
    "completion": ("achievement_completions", "id", "completion_id", False),
    "proofs": ("proofs", "completion_id", "id", True),
    "evaluations": ("evaluations", "achievement_id", "id", True),
}

# Поля, которые PostgREST отдаёт как вложенные объекты прямо в вьюхе.
_VIEW_EMBEDS = frozenset({"category", "creator"})


def file_id_for_path(path: str) -> str:
    """Детерминированный Appwrite-safe fileId (ровно 36 символов)."""
    return "f_" + hashlib.sha1(path.encode("utf-8")).hexdigest()[:35]


@dataclass
class _Filter:
    kind: str
    field: str
    value: Any


class _NotProxy:
    def __init__(self, query: _TableQuery):
        self._query = query

    def is_(self, field: str, value: Any) -> _TableQuery:
        self._query._filters.append(_Filter("not_is", field, value))
        return self._query

    def eq(self, field: str, value: Any) -> _TableQuery:
        self._query._filters.append(_Filter("neq", field, value))
        return self._query


class _TableQuery:
    """Минимальный query-builder, совместимый с supabase-py."""

    def __init__(self, client: AppwriteCompatClient, table: str):
        self.client = client
        self.table = table
        self._op = "select"
        self._select = "*"
        self._filters: list[_Filter] = []
        self._orders: list[tuple[str, bool, bool | None]] = []
        self._limit: int | None = None
        self._offset: int | None = None
        self._payload: Any = None
        self._on_conflict: str | None = None
        self._maybe_single = False
        self._single = False
        self._count: str | None = None

    def select(self, fields: str = "*", count: str | None = None) -> _TableQuery:
        self._select = fields
        self._count = count
        if self._op == "select":
            return self
        self._op = "select"
        return self

    def eq(self, field: str, value: Any) -> _TableQuery:
        self._filters.append(_Filter("eq", field, value))
        return self

    def neq(self, field: str, value: Any) -> _TableQuery:
        self._filters.append(_Filter("neq", field, value))
        return self

    def in_(self, field: str, values: list[Any]) -> _TableQuery:
        self._filters.append(_Filter("in", field, list(values)))
        return self

    def ilike(self, field: str, pattern: str) -> _TableQuery:
        self._filters.append(_Filter("ilike", field, pattern))
        return self

    def is_(self, field: str, value: Any) -> _TableQuery:
        self._filters.append(_Filter("is", field, value))
        return self

    def gte(self, field: str, value: Any) -> _TableQuery:
        self._filters.append(_Filter("gte", field, value))
        return self

    def gt(self, field: str, value: Any) -> _TableQuery:
        self._filters.append(_Filter("gt", field, value))
        return self

    def lte(self, field: str, value: Any) -> _TableQuery:
        self._filters.append(_Filter("lte", field, value))
        return self

    def lt(self, field: str, value: Any) -> _TableQuery:
        self._filters.append(_Filter("lt", field, value))
        return self

    def contains(self, field: str, value: Any) -> _TableQuery:
        self._filters.append(_Filter("contains", field, value))
        return self

    @property
    def not_(self) -> _NotProxy:
        # В supabase-py ``not_`` — свойство (``query.not_.is_(...)``).
        return _NotProxy(self)

    def order(
        self,
        field: str,
        desc: bool = False,
        nullsfirst: bool | None = None,
        **_kwargs: Any,
    ) -> _TableQuery:
        self._orders.append((field, bool(desc), nullsfirst))
        return self

    def limit(self, n: int) -> _TableQuery:
        self._limit = int(n)
        return self

    def range(self, start: int, end: int) -> _TableQuery:
        self._offset = int(start)
        self._limit = int(end) - int(start) + 1
        return self

    def maybe_single(self) -> _TableQuery:
        self._maybe_single = True
        self._limit = 1
        return self

    def single(self) -> _TableQuery:
        self._single = True
        self._limit = 1
        return self

    def insert(self, payload: Any) -> _TableQuery:
        self._op = "insert"
        self._payload = payload
        return self

    def update(self, payload: Any) -> _TableQuery:
        self._op = "update"
        self._payload = payload
        return self

    def delete(self) -> _TableQuery:
        self._op = "delete"
        return self

    def upsert(
        self, payload: Any, on_conflict: str | None = None, **_kwargs: Any
    ) -> _TableQuery:
        self._op = "upsert"
        self._payload = payload
        self._on_conflict = on_conflict
        return self

    def execute(self) -> ExecResult:
        return self.client._execute(self)

    def __await__(self):  # pragma: no cover - serвисы используют sync API
        async def _result() -> ExecResult:
            return self.execute()

        return _result().__await__()


class _RPCQuery:
    def __init__(
        self, client: AppwriteCompatClient, name: str, params: dict[str, Any] | None
    ):
        self.client = client
        self.name = name
        self.params = params or {}

    def execute(self) -> ExecResult:
        return self.client._execute_rpc(self.name, self.params)

    def __await__(self):  # pragma: no cover
        async def _result() -> ExecResult:
            return self.execute()

        return _result().__await__()


class _StorageBucket:
    """Замена ``client.storage.from_('proofs')`` на Appwrite Storage."""

    def __init__(self, client: AppwriteCompatClient, bucket: str):
        self.client = client
        self.bucket = bucket or bucket_id()

    def create_signed_url(self, path: str, expires_in: int = 3600) -> dict[str, str]:
        # Приватный бакет: наружу отдаём внутренний путь, который подписывает
        # серверный прокси /storage/proofs/{path}. API-ключ в URL не попадает.
        import hashlib
        import hmac
        import time
        from urllib.parse import quote

        settings = get_settings()
        expires = int(time.time()) + int(expires_in)
        signature = hmac.new(
            settings.appwrite_key.encode("utf-8"),
            f"{path}:{expires}".encode(),
            hashlib.sha256,
        ).hexdigest()[:32]
        base = settings.app_url.rstrip("/")
        url = (
            f"{base}/storage/proofs/{quote(path, safe='/')}"
            f"?expires={expires}&sig={signature}"
        )
        return {"signedURL": url, "signedUrl": url}

    def get_public_url(self, path: str) -> str:
        return self.create_signed_url(path)["signedURL"]

    def upload(
        self,
        path: str,
        content: bytes,
        file_options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from app.services.storage_appwrite import upload_file

        return upload_file(
            path,
            content,
            (file_options or {}).get("content-type"),
        )

    def remove(self, paths: list[str]) -> list[dict[str, Any]]:
        from app.services.storage_appwrite import AppwriteStorageError, remove_file

        out: list[dict[str, Any]] = []
        for path in paths:
            try:
                remove_file(path)
                out.append({"path": path})
            except AppwriteStorageError as exc:
                out.append({"path": path, "error": str(exc)[:200]})
        return out

    def download(self, path: str) -> bytes:
        from app.services.storage_appwrite import download_file

        return download_file(path)


class _StorageCompat:
    def __init__(self, client: AppwriteCompatClient):
        self.client = client

    def from_(self, bucket: str) -> _StorageBucket:
        return _StorageBucket(self.client, bucket)


@dataclass
class _CompatAuthUser:
    id: str
    email: str | None = None
    phone: str | None = None
    user_metadata: dict[str, Any] = dataclass_field(default_factory=dict)
    app_metadata: dict[str, Any] = dataclass_field(default_factory=dict)
    created_at: str | None = None


@dataclass
class _CompatAuthSession:
    access_token: str
    refresh_token: str
    expires_in: int | None = None


@dataclass
class _CompatAuthResponse:
    user: _CompatAuthUser | None = None
    session: _CompatAuthSession | None = None


def _user_from_raw(raw: Mapping[str, Any] | None) -> _CompatAuthUser:
    data = dict(raw or {})
    return _CompatAuthUser(
        id=str(data.get("id") or data.get("user_id") or ""),
        email=data.get("email"),
        phone=data.get("phone"),
        user_metadata=dict(data.get("user_metadata") or {}),
        app_metadata=dict(data.get("app_metadata") or {}),
        created_at=data.get("created_at"),
    )


def _auth_response(raw: Mapping[str, Any] | None) -> _CompatAuthResponse:
    data = dict(raw or {})
    session_raw = data.get("session")
    session = None
    if isinstance(session_raw, Mapping):
        session = _CompatAuthSession(
            access_token=str(session_raw.get("access_token") or ""),
            refresh_token=str(session_raw.get("refresh_token") or ""),
            expires_in=session_raw.get("expires_in"),
        )
    return _CompatAuthResponse(user=_user_from_raw(data.get("user")), session=session)


class _AuthCompat:
    """Передача Auth-вызовов в Appwrite Accounts/Users API.

    Supabase-клиенты возвращают объекты с атрибутами ``.user``/``.session``,
    а не словари, поэтому адаптер оборачивает ответы ``auth_appwrite`` в
    совместимые dataclass-объекты.
    """

    def __init__(self, client: AppwriteCompatClient):
        self.client = client
        self.admin = self

    def get_user(self, jwt: str | None = None) -> _CompatAuthResponse:
        from app.services.auth_appwrite import get_user

        return _CompatAuthResponse(
            user=_user_from_raw(get_user(jwt or self.client.access_token or ""))
        )

    def get_user_by_id(self, uid: str) -> _CompatAuthResponse:
        from app.services.auth_appwrite import get_user_by_id

        return _CompatAuthResponse(user=_user_from_raw(get_user_by_id(uid)))

    def sign_in_with_password(self, credentials: dict[str, Any]) -> _CompatAuthResponse:
        from app.services.auth_appwrite import sign_in_with_password

        return _auth_response(
            sign_in_with_password(
                credentials["email"],
                credentials["password"],
            )
        )

    def sign_up(self, credentials: dict[str, Any]) -> _CompatAuthResponse:
        from app.services.auth_appwrite import sign_up

        options = credentials.get("options") or {}
        return _auth_response(
            sign_up(
                credentials["email"],
                credentials["password"],
                options.get("data"),
            )
        )

    def refresh_session(self, refresh_token: str) -> _CompatAuthResponse:
        from app.services.auth_appwrite import refresh_session

        return _auth_response(refresh_session(refresh_token))

    def sign_out(self) -> None:
        from app.services.auth_appwrite import sign_out

        if self.client.access_token:
            sign_out(self.client.access_token)

    def set_session(self, access_token: str, refresh_token: str) -> None:
        self.client.access_token = access_token
        self.client.refresh_token = refresh_token

    def reset_password_for_email(
        self, email: str, redirect_to: str | None = None
    ) -> None:
        from app.services.auth_appwrite import reset_password_for_email

        reset_password_for_email(email, redirect_to or "")

    def update_user(self, attrs: dict[str, Any]) -> _CompatAuthResponse:
        from app.services.auth_appwrite import update_password

        if "password" not in attrs:
            raise NotImplementedError(
                "update_user supports only password in Appwrite compat"
            )
        return _CompatAuthResponse(
            user=_user_from_raw(
                update_password(self.client.access_token or "", attrs["password"])
            )
        )

    # --- Admin API (service client) -------------------------------------
    def update_user_by_id(self, uid: str, attrs: dict[str, Any]) -> _CompatAuthResponse:
        from app.services.auth_appwrite import update_user_by_id

        return _CompatAuthResponse(user=_user_from_raw(update_user_by_id(uid, attrs)))

    def list_users(self, page: int = 1, per_page: int = 100) -> list[_CompatAuthUser]:
        from app.services.auth_appwrite import list_users

        result = list_users(page=page, per_page=per_page)
        return [_user_from_raw(item) for item in result.get("users", [])]

    def create_user(self, attrs: dict[str, Any]) -> _CompatAuthResponse:
        from app.services.auth_appwrite import create_user

        metadata = attrs.get("user_metadata") or attrs.get("data")
        created = create_user(
            str(attrs.get("email") or ""),
            str(attrs.get("password") or ""),
            dict(metadata) if metadata else None,
        )
        if attrs.get("email_confirm"):
            from app.services.auth_appwrite import update_user_by_id

            created = update_user_by_id(
                str(created.get("id") or ""), {"email_verification": True}
            )
        return _CompatAuthResponse(user=_user_from_raw(created))


class AppwriteCompatClient:
    def __init__(self) -> None:
        self.access_token: str | None = None
        self.refresh_token: str | None = None
        self.storage = _StorageCompat(self)
        self.auth = _AuthCompat(self)

    def table(self, name: str) -> _TableQuery:
        return _TableQuery(self, name)

    def rpc(self, name: str, params: dict[str, Any] | None = None) -> _RPCQuery:
        return _RPCQuery(self, name, params)

    # ------------------------------------------------------------------ execute
    def _execute(self, query: _TableQuery) -> ExecResult:
        if query._op == "insert":
            return self._execute_insert(query)
        if query._op == "update":
            return self._execute_update(query)
        if query._op == "delete":
            return self._execute_delete(query)
        if query._op == "upsert":
            return self._execute_upsert(query)
        return self._execute_select(query)

    def _collection(self, table: str) -> str:
        if table == VIEW_NAME:
            return "achievements"
        return table

    @staticmethod
    def _rows(payload: Any) -> tuple[list[dict[str, Any]], bool]:
        if isinstance(payload, list):
            return [dict(row) for row in payload], True
        return [dict(payload)], False

    def _execute_insert(self, query: _TableQuery) -> ExecResult:
        databases = get_databases()
        db = database_id()
        coll = self._collection(query.table)
        rows, _ = self._rows(query._payload)
        created = [
            self._insert_one(databases, db, coll, row, query.table) for row in rows
        ]
        # supabase-py всегда возвращает список строк, даже для одного объекта.
        return ExecResult(created)

    def _execute_update(self, query: _TableQuery) -> ExecResult:
        databases = get_databases()
        db = database_id()
        coll = self._collection(query.table)
        docs = self._fetch_documents(databases, db, coll, query)
        out: list[dict[str, Any]] = []
        for doc in docs:
            updated = databases.update_document(
                db, coll, doc["$id"], data=dict(query._payload or {})
            )
            out.append(self._doc_to_row(updated, query.table))
        return ExecResult(out)

    def _execute_delete(self, query: _TableQuery) -> ExecResult:
        databases = get_databases()
        db = database_id()
        coll = self._collection(query.table)
        docs = self._fetch_documents(databases, db, coll, query)
        out: list[dict[str, Any]] = []
        for doc in docs:
            databases.delete_document(db, coll, doc["$id"])
            out.append(self._doc_to_row(doc, query.table))
        return ExecResult(out)

    def _execute_upsert(self, query: _TableQuery) -> ExecResult:
        databases = get_databases()
        db = database_id()
        coll = self._collection(query.table)
        rows, _ = self._rows(query._payload)
        conflict_fields = [
            f.strip() for f in (query._on_conflict or "").split(",") if f.strip()
        ]
        out: list[dict[str, Any]] = []
        for row in rows:
            existing = None
            for field in conflict_fields:
                if field in row:
                    found = databases.list_documents(
                        db,
                        coll,
                        queries=[Query.equal(field, [row[field]]), Query.limit(1)],
                    ).get("documents", [])
                    if found:
                        existing = found[0]
                        break
            if existing is None and "id" in row:
                found = databases.list_documents(
                    db,
                    coll,
                    queries=[Query.equal("id", [row["id"]]), Query.limit(1)],
                ).get("documents", [])
                existing = found[0] if found else None
            if existing is not None:
                updated = databases.update_document(
                    db, coll, existing["$id"], data=self._sanitize(row)
                )
                out.append(self._doc_to_row(updated, query.table))
            else:
                out.append(self._insert_one(databases, db, coll, row, query.table))
        # Как и insert, Supabase upsert возвращает список строк.
        return ExecResult(out)

    def _execute_select(self, query: _TableQuery) -> ExecResult:
        databases = get_databases()
        db = database_id()
        coll = self._collection(query.table)
        is_view = query.table == VIEW_NAME

        if is_view:
            docs = self._fetch_documents(
                databases, db, coll, query, server_filters=False
            )
            cache = self._view_cache(databases, db)
            rows = [self._enrich_view_row(row, cache) for row in docs]
            rows = self._filter_client_side(rows, query._filters)
            rows = self._sort_client_side(rows, query._orders)
            count = len(rows) if query._count else None
            rows = self._paginate(rows, query)
        else:
            docs = self._fetch_documents(databases, db, coll, query)
            rows = [self._doc_to_row(doc, query.table) for doc in docs]
            rows = self._filter_client_side(rows, query._filters)
            if self._has_client_filters(query._filters):
                rows = self._sort_client_side(rows, query._orders)
                count = len(rows) if query._count else None
                rows = self._paginate(rows, query)
            else:
                count = None
                if query._count:
                    count = self._count_documents(databases, db, coll, query)
            rows = self._attach_relations(rows, query._select, databases, db)

        if query._maybe_single:
            return ExecResult(rows[0] if rows else None, count)
        if query._single:
            if not rows:
                raise LookupError("Строка не найдена")
            return ExecResult(rows[0], count)
        return ExecResult(rows, count)

    # --------------------------------------------------------------- documents
    def _fetch_documents(
        self,
        databases: Any,
        db: str,
        coll: str,
        query: _TableQuery,
        *,
        server_filters: bool = True,
    ) -> list[dict[str, Any]]:
        server = self._server_queries(query._filters) if server_filters else []
        # Вьюха ``public_achievements`` материализуется в Python, поэтому её
        # фильтры, сортировка и пагинация не могут уйти на сервер: Appwrite не
        # знает вычисляемых колонок вроде ``sort_strength``. Для таких запросов
        # забираем все строки чанками и обрабатываем локально.
        client_only = not server_filters or self._has_client_filters(query._filters)

        if client_only:
            return self._fetch_all_documents(databases, db, coll, server)

        order_queries = [self._order_query(*order) for order in query._orders]
        queries = list(server) + order_queries
        if query._offset is not None:
            queries.append(Query.offset(query._offset))
        if query._limit is not None:
            queries.append(Query.limit(query._limit))

        result = databases.list_documents(db, coll, queries=queries)
        raw = (
            result.get("documents", [])
            if isinstance(result, dict)
            else getattr(result, "documents", [])
        )
        return [dict(doc) if not isinstance(doc, dict) else doc for doc in raw]

    def _fetch_all_documents(
        self,
        databases: Any,
        db: str,
        coll: str,
        server_queries: list[Any],
    ) -> list[dict[str, Any]]:
        """Забрать все подходящие строки чанками для локальной обработки."""
        out: list[dict[str, Any]] = []
        offset = 0
        while offset < 20_000:
            queries = [
                *server_queries,
                Query.limit(_CLIENT_SIDE_BATCH),
                Query.offset(offset),
            ]
            result = databases.list_documents(db, coll, queries=queries)
            raw = (
                result.get("documents", [])
                if isinstance(result, dict)
                else getattr(result, "documents", [])
            )
            page = [dict(doc) if not isinstance(doc, dict) else doc for doc in raw]
            out.extend(page)
            if len(page) < _CLIENT_SIDE_BATCH:
                break
            offset += _CLIENT_SIDE_BATCH
        return out

    def _count_documents(
        self, databases: Any, db: str, coll: str, query: _TableQuery
    ) -> int:
        queries = self._server_queries(query._filters) + [Query.limit(1)]
        result = databases.list_documents(db, coll, queries=queries)
        if isinstance(result, dict) and "total" in result:
            return int(result["total"])
        docs = result.get("documents", []) if isinstance(result, dict) else []
        return len(docs)

    def _insert_one(
        self,
        databases: Any,
        db: str,
        coll: str,
        row: dict[str, Any],
        table: str,
    ) -> dict[str, Any]:
        data = self._sanitize(row)
        # Коллекции без числового ``id`` используют документ-id из другого
        # поля. Добавлять им ``id`` нельзя: Appwrite отвергнет неизвестный
        # атрибут.
        doc_id_field = _DOC_ID_FIELDS.get(table)
        if doc_id_field is not None:
            data.pop("id", None)
            value = data.get(doc_id_field)
            if value in (None, ""):
                raise ValueError(f"{table}.{doc_id_field} is required for insert")
            created = databases.create_document(db, coll, str(value)[:36], data=data)
            return self._doc_to_row(created, table)

        explicit_id = "id" in data and data["id"] not in (None, "")
        # Счётчик ``id_counters`` может отставать от реальных id после ручных
        # удалений или частично провалившихся прогонов. Тогда выделенный id
        # уже существует: подтягиваем счётчик за max(id) и пробуем снова.
        attempts = 1 if explicit_id else 5
        for attempt in range(attempts):
            if not explicit_id:
                data["id"] = self._next_id(databases, db, coll, table)
            doc_id = str(data["id"])[:36]
            try:
                created = databases.create_document(db, coll, doc_id, data=data)
                return self._doc_to_row(created, table)
            except AppwriteException as exc:
                if explicit_id or not _is_conflict(exc) or attempt == attempts - 1:
                    raise
                self._sync_counter_past_existing(databases, db, coll)
        raise RuntimeError(f"Не удалось выделить свободный id для коллекции {coll}")

    def _sync_counter_past_existing(self, databases: Any, db: str, coll: str) -> None:
        """Сдвинуть счётчик коллекции за пределы существующих числовых id."""
        next_value = self._max_numeric_id(databases, db, coll) + 1
        try:
            databases.update_document(
                db,
                COUNTER_COLLECTION,
                coll,
                data={"next_value": next_value},
            )
        except AppwriteException:
            try:
                databases.create_document(
                    db,
                    COUNTER_COLLECTION,
                    coll,
                    data={"next_value": next_value},
                )
            except AppwriteException as exc:
                logger.debug("Не удалось синхронизировать счётчик %s: %s", coll, exc)

    def _next_id(self, databases: Any, db: str, coll: str, table: str) -> int | str:
        if table == "profiles":
            return str(uuid.uuid4())
        for _ in range(5):
            try:
                counter = databases.get_document(db, COUNTER_COLLECTION, coll)
                value = int(counter["next_value"])
                databases.update_document(
                    db,
                    COUNTER_COLLECTION,
                    coll,
                    data={"next_value": value + 1},
                )
                return value
            except AppwriteException:
                # Счётчик не заведён миграцией. Нельзя начинать с 1: после
                # переноса данных документы с такими id уже существуют.
                next_value = self._max_numeric_id(databases, db, coll) + 1
                try:
                    databases.create_document(
                        db,
                        COUNTER_COLLECTION,
                        coll,
                        data={"next_value": next_value + 1},
                    )
                    return next_value
                except AppwriteException as exc:
                    logger.debug("Не удалось создать счётчик %s: %s", coll, exc)
                    continue
        raise RuntimeError(f"Не удалось выделить id для коллекции {coll}")

    @staticmethod
    def _max_numeric_id(databases: Any, db: str, coll: str) -> int:
        largest = 0
        offset = 0
        while offset < 100_000:
            result = databases.list_documents(
                db,
                coll,
                queries=[
                    Query.select(["id"]),
                    Query.limit(_CLIENT_SIDE_BATCH),
                    Query.offset(offset),
                ],
            )
            raw = (
                result.get("documents", [])
                if isinstance(result, dict)
                else getattr(result, "documents", [])
            )
            for doc in raw:
                try:
                    largest = max(largest, int(doc.get("id")))
                except (TypeError, ValueError):
                    continue
            if len(raw) < _CLIENT_SIDE_BATCH:
                break
            offset += _CLIENT_SIDE_BATCH
        return largest

    @staticmethod
    def _sanitize(row: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in row.items():
            if key.startswith("$"):
                continue
            if isinstance(value, Decimal):
                out[key] = float(value)
            elif isinstance(value, (dict, list)):
                out[key] = json.dumps(value, ensure_ascii=False)
            elif isinstance(value, datetime):
                out[key] = value.astimezone(UTC).isoformat()
            else:
                out[key] = value
        return out

    @staticmethod
    def _doc_to_row(doc: dict[str, Any], table: str) -> dict[str, Any]:
        row: dict[str, Any] = {}
        for key, value in doc.items():
            if not key.startswith("$"):
                row[key] = value
        if "id" not in row and table == "profiles" and "user_id" in row:
            row["id"] = row["user_id"]
        for key in ("payload", "canonical_payload"):
            if key in row and isinstance(row[key], str):
                try:
                    row[key] = json.loads(row[key])
                except (ValueError, TypeError):
                    pass
        return row

    # ---------------------------------------------------------------- filtering
    @staticmethod
    def _has_client_filters(filters: list[_Filter]) -> bool:
        return any(f.kind in {"ilike", "contains", "not_is"} for f in filters)

    def _server_queries(self, filters: list[_Filter]) -> list[Any]:
        if Query is None:
            raise RuntimeError("Appwrite SDK не установлен")
        out: list[Any] = []
        for item in filters:
            value = item.value
            if item.kind == "eq":
                out.append(Query.equal(item.field, [value]))
            elif item.kind == "neq":
                out.append(Query.not_equal(item.field, [value]))
            elif item.kind == "in":
                out.append(Query.equal(item.field, list(value)))
            elif item.kind == "is":
                if self._is_null(value):
                    out.append(Query.is_null(item.field))
                elif item.field not in {"used_at", "revoked_at"}:
                    out.append(Query.is_not_null(item.field))
            elif item.kind == "gte":
                out.append(Query.greater_than_equal(item.field, value))
            elif item.kind == "gt":
                out.append(Query.greater_than(item.field, value))
            elif item.kind == "lte":
                out.append(Query.less_than_equal(item.field, value))
            elif item.kind == "lt":
                out.append(Query.less_than(item.field, value))
        return out

    @staticmethod
    def _is_null(value: Any) -> bool:
        return value is None or (isinstance(value, str) and value.lower() in _NULL_LIKE)

    @staticmethod
    def _order_query(field: str, desc: bool, nullsfirst: bool | None) -> Any:
        if desc:
            return Query.order_desc(field)
        return Query.order_asc(field)

    def _filter_client_side(
        self, rows: list[dict[str, Any]], filters: list[_Filter]
    ) -> list[dict[str, Any]]:
        """Применить фильтры локально.

        Используется для материализованной вьюхи и для фильтров, которые
        Appwrite не умеет (``ilike``/``contains``). Для вьюхи сюда попадают
        все фильтры, включая ``eq``/``in``/``is``, поэтому набор должен быть
        полным — иначе фильтр по вычисляемым колонкам молча игнорируется.
        """
        if not filters:
            return rows

        def matches(row: dict[str, Any], item: _Filter) -> bool:
            actual = row.get(item.field)
            value = item.value
            if item.kind == "eq":
                return actual == value
            if item.kind == "neq":
                return actual is not None and actual != value
            if item.kind == "in":
                return actual in list(value)
            if item.kind == "ilike":
                return bool(_like_regex(str(value)).match(str(actual or "")))
            if item.kind == "contains":
                if isinstance(actual, list):
                    return value in actual
                return str(value) in str(actual or "")
            if item.kind in {"is", "not_is"}:
                if self._is_null(value):
                    # ``eq null`` → IS NULL, ``not_.is_(null)`` → IS NOT NULL.
                    return actual is None if item.kind == "is" else actual is not None
                return actual == value if item.kind == "is" else actual != value
            if actual is None:
                return False
            try:
                if item.kind == "gte":
                    return actual >= value
                if item.kind == "gt":
                    return actual > value
                if item.kind == "lte":
                    return actual <= value
                if item.kind == "lt":
                    return actual < value
            except TypeError:
                return False
            return True

        return [row for row in rows if all(matches(row, item) for item in filters)]

    @staticmethod
    def _sort_client_side(
        rows: list[dict[str, Any]],
        orders: list[tuple[str, bool, bool | None]],
    ) -> list[dict[str, Any]]:
        if not orders:
            return rows
        out = list(rows)
        for field, desc, nullsfirst in reversed(orders):
            # None должен попадать в конец (ASC) или в начало (DESC) как в
            # PostgreSQL, но без сравнения None с числом/строкой.
            nulls_last = (not desc) if nullsfirst is None else not nullsfirst
            non_null = [row for row in out if row.get(field) is not None]
            nulls = [row for row in out if row.get(field) is None]
            non_null.sort(key=lambda row, field=field: row.get(field), reverse=desc)
            out = non_null + nulls if nulls_last else nulls + non_null
        return out

    @staticmethod
    def _paginate(
        rows: list[dict[str, Any]], query: _TableQuery
    ) -> list[dict[str, Any]]:
        start = query._offset or 0
        end = None if query._limit is None else start + query._limit
        return rows[start:end]

    # -------------------------------------------------------------- relations
    def _attach_relations(
        self,
        rows: list[dict[str, Any]],
        select: str,
        databases: Any,
        db: str,
    ) -> list[dict[str, Any]]:
        relations: list[tuple[str, str, str, set[str], bool]] = []
        for match in _RELATION_RE.finditer(select or ""):
            alias = match.group("alias") or match.group("table")
            table = match.group("table")
            if alias in _VIEW_EMBEDS and table in _VIEW_EMBEDS:
                continue
            spec = _RELATIONS.get(alias)
            if spec is None:
                continue
            rel_coll, child_field, _parent_field, many = spec
            cols = {c.strip() for c in match.group("cols").split(",") if c.strip()}
            relations.append((alias, rel_coll, child_field, cols, many))

        if not relations or not rows:
            return rows

        out: list[dict[str, Any]] = []
        for row in rows:
            enriched = dict(row)
            for alias, rel_coll, child_field, cols, many in relations:
                parent_value = self._relation_parent(row, alias)
                if parent_value is None:
                    enriched[alias] = [] if many else None
                    continue
                found = databases.list_documents(
                    db,
                    rel_coll,
                    queries=[
                        Query.equal(child_field, [parent_value]),
                        Query.limit(100),
                    ],
                ).get("documents", [])
                related = [self._doc_to_row(doc, rel_coll) for doc in found]
                if cols and "*" not in cols:
                    related = [
                        {k: v for k, v in item.items() if k in cols} for item in related
                    ]
                enriched[alias] = related if many else (related[0] if related else None)
            out.append(enriched)
        return out

    @staticmethod
    def _relation_parent(row: dict[str, Any], alias: str) -> Any:
        spec = _RELATIONS.get(alias)
        if spec is None:
            return None
        _rel_coll, _child_field, parent_field, _many = spec
        return row.get(parent_field)

    # ------------------------------------------------------------------- view
    def _view_cache(self, databases: Any, db: str) -> dict[str, dict]:
        """Одним пакетом загрузить данные для материализации вьюхи.

        ``public_achievements`` вычисляется в Python, поэтому наивная
        материализация по строке даёт 4 HTTP-запроса на достижение (N+1) и
        упирается в лимиты/обрывы соединения. Здесь всё нужное читается
        чанками один раз на запрос.
        """

        def all_rows(coll: str) -> list[dict[str, Any]]:
            return [
                dict(doc) for doc in self._fetch_all_documents(databases, db, coll, [])
            ]

        ratings: dict[str, dict] = {}
        for rating in all_rows("achievement_temporary_ratings"):
            key = str(rating.get("achievement_id"))
            if key not in ratings:
                ratings[key] = rating
        applications = {
            str(app.get("id")): app
            for app in all_rows("top5_applications")
            if app.get("status") == "approved"
        }
        return {
            "ratings": ratings,
            "applications": applications,
            "categories": {str(doc.get("id")): doc for doc in all_rows("categories")},
            "profiles": {str(doc.get("id")): doc for doc in all_rows("profiles")},
        }

    def _enrich_view_row(
        self, row: dict[str, Any], cache: dict[str, dict]
    ) -> dict[str, Any]:
        """Материализация ``public_achievements`` (миграция 027)."""
        achievement_id = row.get("id")
        temp: dict[str, Any] | None = None
        rating = cache["ratings"].get(str(achievement_id))
        if (
            rating is not None
            and str(rating.get("application_id")) in cache["applications"]
        ):
            temp = rating
        evaluation_count = int(row.get("evaluation_count") or 0)
        is_temporary = bool(temp is not None and evaluation_count < 3)
        temp_strength = temp.get("strength") if is_temporary else None
        temp_rating = temp.get("rating") if is_temporary else None
        enriched = dict(row)
        if evaluation_count < 3 and temp_strength is not None:
            sort_strength = temp_strength
        else:
            sort_strength = row.get("bt_strength")
        enriched.update(
            {
                "permanent_rank": row.get("rank"),
                "is_temporary": is_temporary,
                "temporary_strength": temp_strength,
                "temporary_rating": temp_rating,
                "temporary_evaluator_count": temp.get("evaluator_count")
                if temp
                else None,
                "sort_strength": sort_strength,
                "in_leaderboard": evaluation_count >= 1 or temp is not None,
                "bt_strength": temp_strength
                if temp_strength is not None
                else row.get("bt_strength"),
                "bt_rating": temp_rating
                if temp_rating is not None
                else row.get("bt_rating"),
            }
        )
        if is_temporary:
            for field in (
                "bt_comparisons",
                "bt_rating_se",
                "bt_rating_ci_low",
                "bt_rating_ci_high",
            ):
                enriched[field] = None
        for embed in _VIEW_EMBEDS:
            if embed in enriched:
                continue
            fk = "category_id" if embed == "category" else "creator_id"
            coll = "categories" if embed == "category" else "profiles"
            if row.get(fk) is None:
                enriched[embed] = None
                continue
            document = cache[coll].get(str(row[fk]))
            if document:
                related = self._doc_to_row(dict(document), coll)
                enriched[embed] = (
                    {k: related[k] for k in ("id", "name", "slug") if k in related}
                    if embed == "category"
                    else {
                        k: related[k]
                        for k in ("id", "username", "display_name", "avatar_url")
                        if k in related
                    }
                )
            else:
                enriched[embed] = None
        return enriched

    # -------------------------------------------------------------------- rpc
    def _execute_rpc(self, name: str, params: dict[str, Any]) -> ExecResult:
        from app.services.rpc import dispatch_rpc

        return dispatch_rpc(name, params, self)


def new_appwrite_compat_client() -> AppwriteCompatClient:
    """Фабрика адаптера, используемая фабриками клиентов приложения."""
    # Ранняя проверка конфигурации даёт понятную ошибку вместо AttributeError.
    get_appwrite_client()
    return AppwriteCompatClient()
