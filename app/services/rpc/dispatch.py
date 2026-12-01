"""Диспетчер серверных RPC и общий слой доступа к Appwrite.

Модуль переносит SQL/триггерную бизнес-логику GAL на Python. Обработчики
работают через ``AppwriteCompatClient`` и не вызывают ``client.rpc()``
рекурсивно: единственная точка входа — :func:`dispatch_rpc`.

Appwrite Databases не предоставляет транзакций. Поэтому все проверки и
дедупликация выполняются до разрушающих записей, а составные операции
(например, отправка прохождения) при сбое откатываются компенсирующими
действиями. Между параллельными запросами остаётся небольшое окно гонки:
уникальность отпечатка и числовых идентификаторов дополнительно должна
поддерживаться схемой/фоновой сверкой.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

try:
    from app.database.results import ExecResult
except ImportError:  # период параллельного cutover: модуль results может ещё не быть
    from app.database.appwrite_compat import ExecResult

PROOF_TYPES = frozenset({"link", "image", "video", "document", "other"})
MAX_COMMENT_LENGTH = 2000
FETCH_PAGE_SIZE = 500

# Соответствие таблиц их числовым первичным ключам. Нужно, чтобы вставить
# документ Appwrite с тем же id, который ожидает SQL-совместимый слой.
_PRIMARY_KEYS: dict[str, str] = {
    "profiles": "user_id",
    "categories": "category_id",
    "achievements": "achievement_id",
    "achievement_completions": "completion_id",
    "proofs": "proof_id",
    "evaluations": "evaluation_id",
    "moderation_reviews": "review_id",
    "reports": "report_id",
    "external_identities": "identity_id",
    "top5_applications": "application_id",
    "top5_evaluations": "evaluation_id",
    "top5_expert_requests": "request_id",
    "top5_events": "event_id",
    "submission_fingerprints": "fingerprint_id",
}

_WHITESPACE_RE = re.compile(r"\s+", re.UNICODE)
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_URL_RE = re.compile(
    r"^([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]*)([^?#]*)(\?[^#]*)?"
)
_PROOF_URL_RE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)


class RpcError(Exception):
    """Ошибка RPC с SQLSTATE-совместимым кодом.

    Сервисы читают ``code``, ``message``, ``details`` и ``hint`` через
    ``getattr``, поэтому атрибуты повторяют форму ошибки PostgREST.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = message
        self.hint = hint or ""
        self.code = code


def _fail(message: str, code: str | None = None, hint: str | None = None) -> None:
    raise RpcError(message, code=code, hint=hint)


def _rows(result: Any) -> list[dict]:
    """Приводит результат query builder к списку словарей."""
    data = getattr(result, "data", result)
    if data is None:
        return []
    if isinstance(data, dict):
        return [data]
    return [dict(item) for item in data]


def _as_int(value: Any, default: int | None = None) -> int | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _row_id(row: Mapping, primary_key: str) -> int | None:
    value = row.get(primary_key)
    if value is None:
        value = row.get("id")
    return _as_int(value)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _fetch_all(
    client,
    table: str,
    select: str = "*",
    *,
    page_size: int = FETCH_PAGE_SIZE,
) -> list[dict]:
    """Читает таблицу постранично.

    Appwrite по умолчанию отдаёт ограниченное число документов, поэтому
    лидерборды и пересчёты не должны полагаться на один ``select()``.
    """
    rows: list[dict] = []
    start = 0
    paginated = True
    while True:
        query = client.table(table).select(select)
        if paginated:
            range_method = getattr(query, "range", None)
            if range_method is None:
                paginated = False
                query = query.limit(page_size)
            else:
                query = range_method(start, start + page_size - 1)
        else:
            query = query.limit(page_size)
        batch = _rows(query.execute())
        rows.extend(batch)
        if len(batch) < page_size or not paginated:
            break
        start += page_size
    return rows


def _select_rows(
    client,
    table: str,
    *,
    filters: Sequence[tuple[str, Any]] = (),
    select: str = "*",
    order: Sequence[tuple[str, bool]] = (),
    limit: int | None = None,
) -> list[dict]:
    query = client.table(table).select(select)
    for field, value in filters:
        query = query.eq(field, value)
    for field, desc in order:
        query = query.order(field, desc=desc)
    if limit is not None:
        query = query.limit(max(0, int(limit)))
    return _rows(query.execute())


def _find_one(client, table: str, filters: Sequence[tuple[str, Any]]) -> dict | None:
    rows = _select_rows(client, table, filters=filters, limit=1)
    return rows[0] if rows else None


def _next_id(client, table: str, primary_key: str) -> int:
    rows = _fetch_all(client, table, primary_key)
    return max((_row_id(row, primary_key) or 0 for row in rows), default=0) + 1


def _insert_row(client, table: str, row: Mapping[str, Any]) -> dict:
    data = dict(row)
    primary_key = _PRIMARY_KEYS.get(table)
    if primary_key is not None:
        if data.get(primary_key) is None:
            data[primary_key] = _next_id(client, table, primary_key)
        # AppwriteCompat выбирает id документа по полю ``id``; без него он
        # может взять user_id и сломать числовой первичный ключ.
        data.setdefault("id", data[primary_key])
    created = _rows(client.table(table).insert(data).execute())
    return created[0] if created else data


def _update_row(
    client,
    table: str,
    primary_key: str,
    row_id: Any,
    payload: Mapping[str, Any],
) -> list[dict]:
    return _rows(
        client.table(table).update(dict(payload)).eq(primary_key, row_id).execute()
    )


def _delete_where(
    client, table: str, filters: Sequence[tuple[str, Any]]
) -> list[dict]:
    query = client.table(table).delete()
    for field, value in filters:
        query = query.eq(field, value)
    return _rows(query.execute())


# --- контекст вызывающего -------------------------------------------------


def _resolve_actor(client, params: Mapping[str, Any] | None = None) -> str | None:
    """Возвращает id текущего пользователя из контекста Appwrite-клиента.

    В self-hosted Appwrite функция получает пользователя отдельно от
    ``AppwriteCompatClient``; хост может положить его в ``client.user_id``,
    ``client.current_user`` или в JWT ``sub``. Явный ``_actor_id`` в params
    оставлен для серверных интеграций.
    """
    explicit = (params or {}).get("_actor_id")
    if explicit:
        return str(explicit)

    for attr in ("user_id", "current_user_id", "auth_user_id", "actor_id"):
        value = getattr(client, attr, None)
        if value:
            return str(value)

    current = getattr(client, "current_user", None)
    if isinstance(current, Mapping):
        value = current.get("id") or current.get("user_id")
        if value:
            return str(value)
    elif current is not None:
        value = getattr(current, "id", None) or getattr(current, "user_id", None)
        if value:
            return str(value)

    token = getattr(client, "access_token", None)
    if isinstance(token, str) and token.count(".") == 2:
        try:
            payload = token.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload))
        except (ValueError, TypeError, json.JSONDecodeError):
            claims = {}
        subject = claims.get("sub")
        if subject:
            return str(subject)
    return None


def _require_actor(client, params: Mapping[str, Any] | None = None) -> str:
    actor = _resolve_actor(client, params)
    if actor is None:
        _fail("AUTH_REQUIRED", "42501")
    return actor


def _client_role(client) -> str | None:
    for attr in ("role", "auth_role", "user_role"):
        value = getattr(client, attr, None)
        if value:
            return str(value).strip().lower()
    current = getattr(client, "current_user", None)
    if isinstance(current, Mapping) and current.get("role"):
        return str(current["role"]).strip().lower()
    if current is not None and getattr(current, "role", None):
        return str(current.role).strip().lower()
    return None


def _is_privileged(client) -> bool:
    role = _client_role(client)
    if role in {"service_role", "service", "admin", "moderator"}:
        return True
    return bool(
        getattr(client, "is_moderator", False)
        or getattr(client, "is_admin", False)
        or getattr(client, "privileged", False)
    )


def _require_moderator(client) -> None:
    """Проверяет модератора, если клиент явно сообщил роль.

    Если роль не передана (прямой серверный вызов), считаем контекст
    доверенным: Appwrite-функция сама решает, какой ключ выдать обработчику.
    """
    role = _client_role(client)
    if role is None and not hasattr(client, "is_moderator"):
        return
    if not _is_privileged(client):
        _fail("NOT_MODERATOR", "42501")


def _require_service_role(client) -> None:
    role = _client_role(client)
    if role is None:
        return
    if role not in {"service_role", "service", "admin"}:
        _fail("SYSTEM_ONLY", "42501")


# --- канонизация и отпечатки ---------------------------------------------


def _canonical_text(value: Any) -> str:
    """Повторяет ``canonical_submission_text`` из миграции 036."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFC", str(value).strip())
    return _WHITESPACE_RE.sub(" ", text).lower()


def _canonical_url(value: Any) -> str:
    """Повторяет ``canonical_submission_url`` из миграции 036."""
    if value is None:
        return ""
    text = str(value).strip()
    match = _URL_RE.match(text)
    if match is None:
        return _canonical_text(text)
    scheme, authority, path, query = match.groups()
    scheme = scheme.lower()
    if scheme not in {"http", "https"}:
        return _canonical_text(text)
    authority = authority.lower()
    if (scheme == "http" and authority.endswith(":80")) or (
        scheme == "https" and authority.endswith(":443")
    ):
        authority = re.sub(r":(80|443)$", "", authority)
    path = path or "/"
    return f"{scheme}://{authority}{path}{query or ''}"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _proof_content_hash(
    proof_type: str, storage_path: str, content_hash: Any = None
) -> str:
    if proof_type == "link":
        return _sha256(_canonical_url(storage_path))
    value = str(content_hash or "").strip().lower()
    if _HASH_RE.fullmatch(value):
        return value
    return "legacy-path:" + _sha256(storage_path)


def _proof_set(proofs: Iterable[Mapping]) -> list[dict]:
    items = [
        {
            "proof_type": str(proof.get("proof_type") or "other"),
            "content_hash": _proof_content_hash(
                str(proof.get("proof_type") or "other"),
                str(proof.get("storage_path") or ""),
                proof.get("content_hash"),
            ),
            "description": _canonical_text(proof.get("description") or ""),
        }
        for proof in proofs
    ]
    items.sort(
        key=lambda item: (
            item["content_hash"],
            item["proof_type"],
            item["description"],
        )
    )
    return items


def _completion_payload(
    *,
    achievement_id: int,
    requested_harder_count: int | None,
    proofs_visible: bool,
    comment: str | None,
    proofs: Iterable[Mapping],
) -> dict:
    return {
        "achievement_id": int(achievement_id),
        "requested_harder_count": requested_harder_count,
        "proofs_visible": bool(proofs_visible),
        "comment": _canonical_text(comment or ""),
        "proofs": _proof_set(proofs),
    }


def _submission_fingerprint(
    submission_type: str, submitter_id: str, payload: Mapping
) -> str:
    envelope = {
        "algorithm_version": 1,
        "submission_type": submission_type,
        "submitter_id": str(submitter_id),
        "payload": payload,
    }
    encoded = json.dumps(
        envelope,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return _sha256(encoded)


def _fingerprint_conflict(
    client,
    *,
    submission_type: str,
    submitter_id: str,
    submission_id: int,
    attempt_no: int,
    payload: Mapping,
    previous_fingerprint: str | None = None,
) -> tuple[str, dict | None]:
    """Проверяет реестр до изменения заявки.

    Возвращает ``(fingerprint, existing_row)``. При дубликате поднимает
    ошибку ``23505 DUPLICATE_SUBMISSION`` до удаления старых доказательств.
    """
    fingerprint = _submission_fingerprint(submission_type, submitter_id, payload)
    existing = _find_one(
        client,
        "submission_fingerprints",
        [
            ("submission_type", submission_type),
            ("submitter_id", str(submitter_id)),
            ("fingerprint", fingerprint),
        ],
    )
    if existing is None:
        return fingerprint, None

    existing_submission = _as_int(existing.get("submission_id"))
    last_attempt = _as_int(existing.get("last_attempt_no"), 1) or 1
    if existing_submission == int(submission_id) and (
        submission_type == "achievement" or attempt_no == last_attempt
    ):
        return fingerprint, existing

    if previous_fingerprint is not None:
        if previous_fingerprint == fingerprint:
            return fingerprint, existing
        previous = _find_one(
            client,
            "submission_fingerprints",
            [
                ("submission_type", submission_type),
                ("submitter_id", str(submitter_id)),
                ("fingerprint", previous_fingerprint),
            ],
        )
        if previous is not None and _as_int(previous.get("submission_id")) == int(
            submission_id
        ):
            return fingerprint, existing

    _fail("DUPLICATE_SUBMISSION", "23505")


def _store_fingerprint(
    client,
    *,
    fingerprint: str,
    submission_type: str,
    submitter_id: str,
    submission_id: int,
    attempt_no: int,
    payload: Mapping,
    existing: Mapping | None,
) -> None:
    now = _now_iso()
    if existing is not None:
        _update_row(
            client,
            "submission_fingerprints",
            "fingerprint_id",
            _row_id(existing, "fingerprint_id"),
            {
                "last_attempt_no": max(
                    _as_int(existing.get("last_attempt_no"), 1) or 1, attempt_no
                ),
                "updated_at": now,
            },
        )
        return
    _insert_row(
        client,
        "submission_fingerprints",
        {
            "submission_type": submission_type,
            "submitter_id": str(submitter_id),
            "fingerprint": fingerprint,
            "submission_id": int(submission_id),
            "first_attempt_no": attempt_no,
            "last_attempt_no": attempt_no,
            "canonical_payload": dict(payload),
            "created_at": now,
            "updated_at": now,
        },
    )


def _register_submission_fingerprint(
    client,
    *,
    submission_type: str,
    submitter_id: str,
    submission_id: int,
    attempt_no: int,
    payload: Mapping,
    previous_fingerprint: str | None = None,
    ignore_existing: bool = False,
) -> str:
    fingerprint, existing = _fingerprint_conflict(
        client,
        submission_type=submission_type,
        submitter_id=submitter_id,
        submission_id=submission_id,
        attempt_no=attempt_no,
        payload=payload,
        previous_fingerprint=previous_fingerprint,
    )
    if ignore_existing and existing is not None:
        return fingerprint
    _store_fingerprint(
        client,
        fingerprint=fingerprint,
        submission_type=submission_type,
        submitter_id=submitter_id,
        submission_id=submission_id,
        attempt_no=attempt_no,
        payload=payload,
        existing=existing,
    )
    return fingerprint


def _normalize_comment(value: Any) -> str | None:
    """Повторяет ``nullif(left(coalesce(p_comment, ''), 2000), '')``."""
    text = "" if value is None else str(value)[:MAX_COMMENT_LENGTH]
    return text or None


def _has_comment(value: Any) -> bool:
    text = "" if value is None else str(value)[:MAX_COMMENT_LENGTH]
    return bool("".join(text.split()))


def _normalize_proofs(raw: Any) -> list[dict]:
    """Проверяет доказательства по правилам триггера ``proofs_content_hash``."""
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            _fail("PROOF_REQUIRED", "22023")
    if not isinstance(raw, list):
        _fail("PROOF_REQUIRED", "22023")

    normalized: list[dict] = []
    seen_hashes: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            _fail("INVALID_PROOF_PATH", "22023")
        proof_type = str(item.get("proof_type") or "other").strip().lower()
        if proof_type not in PROOF_TYPES:
            _fail("INVALID_PROOF_PATH", "22023")
        storage_path = str(item.get("storage_path") or "").strip()
        description = str(item.get("description") or "").strip()
        if proof_type == "link":
            if not _PROOF_URL_RE.fullmatch(storage_path):
                _fail("INVALID_PROOF_URL", "22023")
            content_hash = _sha256(_canonical_url(storage_path))
        else:
            if storage_path.lower().startswith(("http://", "https://")):
                _fail("INVALID_PROOF_PATH", "23514")
            if not storage_path:
                _fail("INVALID_PROOF_PATH", "23514")
            content_hash = str(item.get("content_hash") or "").strip().lower()
            if not _HASH_RE.fullmatch(content_hash):
                _fail("PROOF_HASH_REQUIRED", "23514")
        if content_hash in seen_hashes:
            _fail("DUPLICATE_PROOF", "23505")
        seen_hashes.add(content_hash)
        normalized.append(
            {
                "storage_path": storage_path,
                "proof_type": proof_type,
                "description": description,
                "content_hash": content_hash,
            }
        )
    normalized.sort(key=lambda proof: proof["storage_path"])
    return normalized


def _scalar_result(name: str, value: Any) -> ExecResult:
    return ExecResult([{name: value}])


# Обработчики импортируются после объявления общих функций: они используют
# этот модуль как инфраструктурный слой, поэтому обратный импорт безопасен
# только когда имена уже определены.
from app.services.rpc import completions as _completions  # noqa: E402
from app.services.rpc import evaluation as _evaluation  # noqa: E402
from app.services.rpc import moderation as _moderation  # noqa: E402
from app.services.rpc import ranking as _ranking  # noqa: E402
from app.services.rpc import top5 as _top5  # noqa: E402

_RPC_HANDLERS = {
    # read
    "achievement_completers": _completions.achievement_completers,
    "user_completed_achievements": _completions.user_completed_achievements,
    "player_leaderboard": _ranking.player_leaderboard,
    "player_leaderboard_page": _ranking.player_leaderboard_page,
    "player_leaderboard_search_page": _ranking.player_leaderboard_search_page,
    "refresh_legacy_submission_fingerprints": (
        _completions.refresh_legacy_submission_fingerprints
    ),
    # write: completions
    "submit_completion_with_proofs": _completions.submit_completion_with_proofs,
    "submit_evaluation": _evaluation.submit_evaluation,
    "set_completion_comment": _moderation.set_completion_comment,
    "remove_completion_proofs": _moderation.remove_completion_proofs,
    "reset_rejected_completion": _moderation.reset_rejected_completion,
    "remove_empty_pending_completion": _moderation.remove_empty_pending_completion,
    "apply_completion_evaluation": _evaluation.apply_completion_evaluation,
    # write: ranking / top5
    "recompute_ranks": _ranking.recompute_ranks,
    "apply_bt_ratings": _ranking.apply_bt_ratings,
    "apply_temporary_ratings": _top5.apply_temporary_ratings,
}


def dispatch_rpc(name: str, params: dict, client) -> ExecResult:
    """Выполняет RPC по имени с параметрами PostgREST.

    ``params`` может содержать служебный ``_actor_id`` для серверных вызовов;
    остальные ключи повторяют имена SQL-функций (``p_*``).
    """
    handler = _RPC_HANDLERS.get(name)
    if handler is None:
        raise NotImplementedError(f"RPC '{name}' is not implemented")
    if client is None or not hasattr(client, "table"):
        raise TypeError("dispatch_rpc requires an AppwriteCompatClient-like client")
    return handler(client, params or {})
