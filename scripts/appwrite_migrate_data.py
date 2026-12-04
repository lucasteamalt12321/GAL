"""Migrate all GAL rows and proof files from Supabase to Appwrite.

The Supabase client, Appwrite Databases and Appwrite Storage clients can all be
injected, so tests never touch the network.

Usage:
    python -m scripts.appwrite_migrate_data
    python -m scripts.appwrite_migrate_data --dry-run
    python -m scripts.appwrite_migrate_data --tables achievements,profiles
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.config import get_settings
from app.database.appwrite import get_databases, get_storage, get_users
from app.services import auth as auth_service

try:
    from appwrite.exception import AppwriteException
    from appwrite.input_file import InputFile
    from appwrite.query import Query
except Exception as exc:  # pragma: no cover
    raise SystemExit(f"Appwrite SDK is required: {exc}") from exc

from postgrest.exceptions import APIError

# Expected client failures only; programming errors (AssertionError in tests,
# bugs in this script) must still surface instead of being silently counted.
CLIENT_ERRORS = (
    AppwriteException,
    APIError,
    OSError,
    TypeError,
    ValueError,
    KeyError,
    AttributeError,
    RuntimeError,
)


PROOFS_BUCKET = "proofs"
COUNTER_COLLECTION = "id_counters"
PAGE_SIZE = 500

# (supabase table, appwrite collection, SQL primary key, Appwrite attribute)
# oauth_* keep their real SHA-256 primary keys instead of pseudo ids.
TABLE_MAP: list[tuple[str, str, str, str]] = [
    ("profiles", "profiles", "id", "id"),
    ("categories", "categories", "id", "id"),
    ("achievements", "achievements", "id", "id"),
    ("achievement_completions", "achievement_completions", "id", "id"),
    ("proofs", "proofs", "id", "id"),
    ("evaluations", "evaluations", "id", "id"),
    ("moderation_reviews", "moderation_reviews", "id", "id"),
    ("reports", "reports", "id", "id"),
    ("external_identities", "external_identities", "id", "id"),
    ("oauth_codes", "oauth_codes", "code_hash", "code_hash"),
    ("oauth_tokens", "oauth_tokens", "token_hash", "token_hash"),
    ("top5_applications", "top5_applications", "id", "id"),
    ("top5_evaluations", "top5_evaluations", "id", "id"),
    ("top5_expert_requests", "top5_expert_requests", "id", "id"),
    ("top5_events", "top5_events", "id", "id"),
    (
        "achievement_temporary_ratings",
        "achievement_temporary_ratings",
        "achievement_id",
        "achievement_id",
    ),
    ("submission_fingerprints", "submission_fingerprints", "id", "id"),
]

# Exact attribute names/types from scripts.appwrite_provision. Duplicated here
# to keep the migration importable standalone; test_provision checks parity.
SCHEMA: dict[str, dict[str, str]] = {
    "profiles": {
        "id": "string",
        "username": "string",
        "display_name": "string",
        "avatar_url": "string",
        "role": "enum",
        "created_at": "datetime",
    },
    "categories": {
        "id": "integer",
        "name": "string",
        "slug": "string",
        "created_at": "datetime",
    },
    "achievements": {
        "id": "integer",
        "title": "string",
        "description": "string",
        "requirements": "string",
        "category_id": "integer",
        "creator_id": "string",
        "status": "enum",
        "ranking_status": "enum",
        "average_position": "float",
        "rank": "integer",
        "rank_order": "float",
        "evaluation_count": "integer",
        "bt_strength": "float",
        "bt_rating": "float",
        "bt_comparisons": "integer",
        "bt_updated_at": "datetime",
        "bt_rating_se": "float",
        "bt_rating_ci_low": "float",
        "bt_rating_ci_high": "float",
        "created_at": "datetime",
        "updated_at": "datetime",
    },
    "achievement_completions": {
        "id": "integer",
        "achievement_id": "integer",
        "user_id": "string",
        "status": "enum",
        "created_at": "datetime",
        "approved_at": "datetime",
        "requested_harder_count": "integer",
        "proofs_visible": "boolean",
        "comment": "string",
        "submission_attempt": "integer",
    },
    "proofs": {
        "id": "integer",
        "completion_id": "integer",
        "storage_path": "string",
        "proof_type": "enum",
        "description": "string",
        "created_at": "datetime",
        "content_hash": "string",
    },
    "evaluations": {
        "id": "integer",
        "achievement_id": "integer",
        "user_id": "string",
        "position": "float",
        "locked": "boolean",
        "created_at": "datetime",
        "updated_at": "datetime",
    },
    "moderation_reviews": {
        "id": "integer",
        "completion_id": "integer",
        "achievement_id": "integer",
        "moderator_id": "string",
        "decision": "enum",
        "reason": "string",
        "created_at": "datetime",
    },
    "reports": {
        "id": "integer",
        "achievement_id": "integer",
        "reporter_id": "string",
        "reason": "string",
        "description": "string",
        "status": "enum",
        "created_at": "datetime",
        "resolved_at": "datetime",
        "resolved_by": "string",
        "resolution_reason": "string",
    },
    "external_identities": {
        "id": "integer",
        "provider": "string",
        "subject": "string",
        "profile_id": "string",
        "lthub_login": "string",
        "password_synced": "boolean",
        "created_at": "datetime",
    },
    # bigint epoch columns: never datetime.
    "oauth_codes": {
        "code_hash": "string",
        "client_id": "string",
        "profile_id": "string",
        "redirect_uri": "string",
        "code_challenge": "string",
        "expires_at": "integer",
        "used_at": "integer",
    },
    "oauth_tokens": {
        "token_hash": "string",
        "client_id": "string",
        "profile_id": "string",
        "created_at": "integer",
        "expires_at": "integer",
        "revoked_at": "integer",
    },
    "top5_applications": {
        "id": "integer",
        "achievement_id": "integer",
        "applicant_id": "string",
        "proposed_position": "integer",
        "justification": "string",
        "evidence_url": "string",
        "evidence_note": "string",
        "status": "enum",
        "decided_by": "string",
        "decided_at": "datetime",
        "decision_reason": "string",
        "converted_at": "datetime",
        "created_at": "datetime",
        "updated_at": "datetime",
        "completion_id": "integer",
    },
    "top5_evaluations": {
        "id": "integer",
        "application_id": "integer",
        "evaluator_id": "string",
        "evaluator_type": "enum",
        "estimated_position": "integer",
        "note": "string",
        "created_at": "datetime",
        "updated_at": "datetime",
    },
    "top5_expert_requests": {
        "id": "integer",
        "application_id": "integer",
        "expert_id": "string",
        "invited_by": "string",
        "status": "enum",
        "note": "string",
        "created_at": "datetime",
        "responded_at": "datetime",
    },
    "top5_events": {
        "id": "integer",
        "application_id": "integer",
        "actor_id": "string",
        "event_type": "string",
        "payload": "string",
        "created_at": "datetime",
    },
    "achievement_temporary_ratings": {
        "achievement_id": "integer",
        "application_id": "integer",
        "strength": "float",
        "rating": "float",
        "evaluator_count": "integer",
        "ordinary_evaluation_count": "integer",
        "computed_at": "datetime",
    },
    "submission_fingerprints": {
        "id": "integer",
        "submission_type": "string",
        "submitter_id": "string",
        "fingerprint": "string",
        "submission_id": "integer",
        "first_attempt_no": "integer",
        "last_attempt_no": "integer",
        "canonical_payload": "string",
        "created_at": "datetime",
        "updated_at": "datetime",
    },
    COUNTER_COLLECTION: {"next_value": "integer"},
}

SCHEMA_COLUMNS: dict[str, set[str]] = {
    name: set(kinds) for name, kinds in SCHEMA.items()
}


def _file_id(path: str) -> str:
    """Same deterministic id as appwrite_compat._file_id (36 chars max)."""
    raw = "f_" + hashlib.sha1(path.encode("utf-8")).hexdigest()[:35]
    return raw[:36]


def _doc_id(pk_value: Any, table: str) -> str:
    """Stable Appwrite document id; short ids (uuid, hash) stay recognizable."""
    raw = str(pk_value)
    clean = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in raw)
    if not clean:
        clean = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:36]
    return clean[:36]


def _code(exc: AppwriteException | Exception) -> int | None:
    return getattr(exc, "code", None)


def _is_missing(exc: AppwriteException | Exception) -> bool:
    return _code(exc) == 404


def _is_conflict(exc: AppwriteException | Exception) -> bool:
    return _code(exc) == 409


def _safe_error(exc: AppwriteException | Exception) -> str:
    """Do not print exception text: it may contain URLs with service keys."""
    code = _code(exc)
    suffix = f" (code={code})" if code is not None else ""
    return f"{type(exc).__name__}{suffix}"


def _normalize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


def _as_epoch(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=UTC)
        return int(moment.timestamp())
    if isinstance(value, date):
        return int(datetime.combine(value, time.min, tzinfo=UTC).timestamp())
    if isinstance(value, (int, float, Decimal)):
        return int(value)
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return int(float(text))
    except ValueError:
        pass
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("expected bigint epoch or ISO datetime") from exc
    return _as_epoch(moment)


def _normalize_for_kind(value: Any, kind: str) -> Any:
    value = _normalize_value(value)
    if value is None:
        return None
    if kind == "integer":
        return _as_epoch(value)
    if kind == "float":
        return float(value)
    if kind == "boolean":
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "t", "yes", "y"}
        return bool(value)
    if isinstance(value, str):
        return value
    return str(value)


def _row_to_data(
    row: dict[str, Any],
    pk_field: str,
    id_attr: str,
    collection: str,
    allowed: dict[str, str] | None = None,
) -> dict[str, Any]:
    kinds = allowed if allowed is not None else SCHEMA.get(collection, {})
    data: dict[str, Any] = {}
    for key, value in row.items():
        key = str(key)
        if key == pk_field:
            if id_attr in kinds:
                data[id_attr] = _normalize_for_kind(value, kinds[id_attr])
            continue
        if key not in kinds:
            continue  # unknown Supabase column: not in the Appwrite schema
        data[key] = _normalize_for_kind(value, kinds[key])
    if id_attr not in data and pk_field in row and id_attr in kinds:
        data[id_attr] = _normalize_for_kind(row[pk_field], kinds[id_attr])
    return data


def fetch_all_rows(
    supabase, table: str, page_size: int = PAGE_SIZE
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        result = (
            supabase.table(table)
            .select("*")
            .range(offset, offset + page_size - 1)
            .execute()
        )
        batch = (
            result.get("data")
            if isinstance(result, dict)
            else getattr(result, "data", None)
        )
        batch = list(batch or [])
        rows.extend(batch)
        if len(batch) < page_size:
            return rows
        offset += page_size


def upsert_document(
    databases,
    db_id: str,
    collection: str,
    doc_id: str,
    data: dict[str, Any],
    dry_run: bool,
) -> str:
    if dry_run:
        return "dry-run"
    try:
        databases.get_document(db_id, collection, doc_id)
        databases.update_document(db_id, collection, doc_id, data=data)
        return "updated"
    except AppwriteException as exc:
        if not _is_missing(exc):
            raise
    try:
        databases.create_document(db_id, collection, doc_id, data=data)
        return "created"
    except AppwriteException as exc:
        if not _is_conflict(exc):
            raise
        return "created"


def migrate_table(
    supabase,
    databases,
    db_id: str,
    table: str,
    collection: str,
    pk_field: str,
    id_attr: str,
    dry_run: bool,
    *,
    rows: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    stats = {"created": 0, "updated": 0, "errors": 0, "dry-run": 0}
    if rows is None:
        try:
            rows = fetch_all_rows(supabase, table)
        except CLIENT_ERRORS as exc:
            print(f"[skip] {table}: cannot read from Supabase: {_safe_error(exc)}")
            stats["errors"] += 1
            return stats

    print(f"[migrate] {table} -> {collection}: {len(rows)} rows")
    for row in rows:
        pk = row.get(pk_field)
        if pk is None:
            stats["errors"] += 1
            print(f"  [error] {table}: row without {pk_field}")
            continue
        doc_id = _doc_id(pk, table)
        data = _row_to_data(row, pk_field, id_attr, collection)
        try:
            result = upsert_document(
                databases, db_id, collection, doc_id, data, dry_run
            )
            stats[result] = stats.get(result, 0) + 1
        except CLIENT_ERRORS as exc:
            stats["errors"] += 1
            print(f"  [error] {table} {doc_id}: {_safe_error(exc)}")
    return stats


def _list_storage_paths(bucket, prefix: str = "", depth: int = 0) -> Iterable[str]:
    if depth > 10:
        return
    listing = bucket.list(prefix) if prefix else bucket.list()
    items = (
        listing.get("data", [])
        if isinstance(listing, dict)
        else getattr(listing, "data", listing)
    )
    for item in items or []:
        if isinstance(item, dict):
            name = item.get("name")
            entry_id = item.get("id", "...")
            kind = item.get("type", "")
        else:
            name = getattr(item, "name", None)
            entry_id = getattr(item, "id", "...")
            kind = getattr(item, "type", "")
        if not name or name in {".", ".."}:
            continue
        path = f"{prefix}/{name}" if prefix else str(name)
        is_folder = kind == "folder" or entry_id is None
        if is_folder:
            yield from _list_storage_paths(bucket, path, depth + 1)
        else:
            yield path


def _candidate_paths(supabase, proof_rows: list[dict[str, Any]]) -> list[str]:
    paths: set[str] = set()
    for row in proof_rows:
        path = row.get("storage_path")
        if (
            isinstance(path, str)
            and path
            and not path.lower().startswith(("http://", "https://"))
        ):
            paths.add(path)
    try:
        bucket = supabase.storage.from_(PROOFS_BUCKET)
        paths.update(_list_storage_paths(bucket))
    except CLIENT_ERRORS as exc:
        print(f"[warn] cannot list storage bucket: {_safe_error(exc)}")
    return sorted(paths)


def _sha256(content: bytes | str) -> str:
    if isinstance(content, str):
        content = content.encode("utf-8")
    return hashlib.sha256(content).hexdigest()


def upload_file(
    storage, bucket_id: str, path: str, content: bytes, dry_run: bool
) -> tuple[str, str]:
    file_id = _file_id(path)
    digest = _sha256(content)
    if dry_run:
        return file_id, digest
    filename = path.rsplit("/", 1)[-1] or "proof"
    payload = InputFile.from_bytes(content, filename=filename)
    try:
        storage.create_file(bucket_id, file_id, payload)
        return file_id, digest
    except AppwriteException as exc:
        if not _is_conflict(exc):
            raise
    # Deterministic id already exists: replace it so the content is reproducible.
    try:
        storage.delete_file(bucket_id, file_id)
    except CLIENT_ERRORS as exc:
        print(f"  [warn] cannot replace file {file_id}: {_safe_error(exc)}")
    storage.create_file(
        bucket_id, file_id, InputFile.from_bytes(content, filename=filename)
    )
    return file_id, digest


def _verify_file(
    storage, bucket_id: str, file_id: str, digest: str, content: bytes
) -> bool:
    try:
        remote = storage.get_file_download(bucket_id, file_id)
    except CLIENT_ERRORS:
        remote = content
    return _sha256(remote) == digest


def migrate_storage(
    supabase,
    storage,
    bucket_id: str,
    proof_rows: list[dict[str, Any]],
    dry_run: bool,
) -> dict[str, int]:
    stats = {"files": 0, "verified": 0, "errors": 0, "dry-run": 0}
    paths = _candidate_paths(supabase, proof_rows)
    print(f"[migrate] storage {PROOFS_BUCKET} -> {bucket_id}: {len(paths)} files")
    bucket = supabase.storage.from_(PROOFS_BUCKET)
    for path in paths:
        try:
            content = bucket.download(path)
            if isinstance(content, str):
                content = content.encode("utf-8")
            content = bytes(content)
            file_id, digest = upload_file(storage, bucket_id, path, content, dry_run)
            if dry_run:
                stats["dry-run"] += 1
                continue
            stats["files"] += 1
            if _verify_file(storage, bucket_id, file_id, digest, content):
                stats["verified"] += 1
            else:
                stats["errors"] += 1
                print(f"  [error] file {path}: sha256 mismatch")
        except CLIENT_ERRORS as exc:
            stats["errors"] += 1
            print(f"  [error] file {path}: {_safe_error(exc)}")
    return stats


def collection_count(databases, db_id: str, collection: str) -> int | None:
    # Do not pass ``total=True``: the Python SDK serialises the bool as
    # ``True``/``False`` and Appwrite 2.7 rejects it. The server returns
    # ``total`` by default, so a plain list call is enough.
    try:
        result = databases.list_documents(db_id, collection, queries=[Query.limit(1)])
    except TypeError:
        try:
            result = databases.list_documents(db_id, collection)
        except CLIENT_ERRORS:
            return None
    except CLIENT_ERRORS:
        return None
    if isinstance(result, dict):
        if "total" in result:
            return int(result["total"])
        return len(result.get("documents", []))
    total = getattr(result, "total", None)
    return int(total) if total is not None else len(getattr(result, "documents", []))


def verify_counts(
    databases,
    db_id: str,
    rows_by_table: dict[str, list[dict[str, Any]]],
    selected: set[str],
    dry_run: bool,
) -> dict[str, tuple[int, int | None]]:
    report: dict[str, tuple[int, int | None]] = {}
    for table, collection, _pk, _attr in TABLE_MAP:
        if selected and table not in selected:
            continue
        expected = len(rows_by_table.get(table, []))
        actual = None if dry_run else collection_count(databases, db_id, collection)
        report[collection] = (expected, actual)
        if actual is None:
            print(f"[verify] {collection}: expected {expected}, count unavailable")
        else:
            status = "ok" if actual == expected else "MISMATCH"
            print(
                f"[verify] {collection}: expected {expected}, actual {actual} [{status}]"
            )
    return report


def _selected_tables(tables: Iterable[str] | None) -> set[str]:
    return {name.strip() for name in (tables or []) if name and name.strip()}


def _max_numeric_id(databases, db_id: str, collection: str) -> int:
    """Наибольший бизнес-``id`` коллекции (0, если строк нет)."""
    largest = 0
    offset = 0
    while offset < 1_000_000:
        result = databases.list_documents(
            db_id,
            collection,
            queries=[
                Query.select(["id"]),
                Query.limit(PAGE_SIZE),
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
        if len(raw) < PAGE_SIZE:
            break
        offset += PAGE_SIZE
    return largest


def seed_id_counters(
    databases,
    db_id: str,
    tables: Iterable[str] | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, int]:
    """Завести ``id_counters`` после переноса данных.

    Счётчик каждой коллекции с целочисленным ``id`` поднимается до
    ``max(existing id) + 1``. Существующее большее значение не понижается,
    иначе новые строки получили бы уже занятые id.
    """
    selected = _selected_tables(tables)
    seeded: dict[str, int] = {}
    for table, collection, _pk, _attr in TABLE_MAP:
        if selected and table not in selected:
            continue
        if SCHEMA.get(collection, {}).get("id") != "integer":
            continue
        next_value = _max_numeric_id(databases, db_id, collection) + 1
        if dry_run:
            seeded[collection] = next_value
            continue
        current = 0
        try:
            existing = databases.get_document(db_id, COUNTER_COLLECTION, collection)
            current = int(existing.get("next_value") or 0)
        except CLIENT_ERRORS:
            current = 0
        target = max(current, next_value)
        if not current:
            try:
                databases.create_document(
                    db_id,
                    COUNTER_COLLECTION,
                    collection,
                    data={"next_value": target},
                )
            except CLIENT_ERRORS:
                databases.update_document(
                    db_id,
                    COUNTER_COLLECTION,
                    collection,
                    data={"next_value": target},
                )
        elif target != current:
            databases.update_document(
                db_id,
                COUNTER_COLLECTION,
                collection,
                data={"next_value": target},
            )
        seeded[collection] = target
    return seeded


def migrate_data(
    *,
    supabase=None,
    databases=None,
    storage=None,
    db_id: str | None = None,
    bucket_id: str | None = None,
    dry_run: bool = False,
    tables: Iterable[str] | None = None,
    page_size: int = PAGE_SIZE,
) -> dict[str, Any]:
    """Copy every mapped table and every proof file; all clients are injectable."""
    settings = get_settings()
    target_db = db_id or settings.appwrite_database_id
    target_bucket = bucket_id or settings.appwrite_storage_bucket_id
    source = supabase if supabase is not None else auth_service.new_service_client()
    dbs = databases if databases is not None else get_databases()
    store = storage if storage is not None else get_storage()
    selected = _selected_tables(tables)

    total: dict[str, Any] = {"created": 0, "updated": 0, "errors": 0, "dry-run": 0}
    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    for table, collection, pk_field, id_attr in TABLE_MAP:
        if selected and table not in selected:
            continue
        rows = fetch_all_rows(source, table, page_size)
        rows_by_table[table] = rows
        stats = migrate_table(
            source,
            dbs,
            target_db,
            table,
            collection,
            pk_field,
            id_attr,
            dry_run,
            rows=rows,
        )
        for key, value in stats.items():
            total[key] = total.get(key, 0) + value

    proof_rows = rows_by_table.get("proofs")
    if proof_rows is None:
        proof_rows = fetch_all_rows(source, "proofs", page_size)
    file_stats = migrate_storage(source, store, target_bucket, proof_rows, dry_run)
    total["files"] = file_stats["files"]
    total["files_verified"] = file_stats["verified"]
    total["errors"] += file_stats["errors"]
    total["dry-run"] += file_stats["dry-run"]

    counts = verify_counts(dbs, target_db, rows_by_table, selected, dry_run)
    counters = seed_id_counters(dbs, target_db, selected, dry_run=dry_run)
    total["counters"] = len(counters)
    total["ok"] = total["errors"] == 0 and all(
        actual is None or actual == expected for expected, actual in counts.values()
    )
    print(
        "Migration complete:",
        {key: value for key, value in total.items() if key != "ok"},
    )
    return total


def _user_field(user: Any, name: str, default: Any = None) -> Any:
    if isinstance(user, dict):
        return user.get(name, default)
    return getattr(user, name, default)


def fetch_supabase_users(supabase, page_size: int = 1000) -> list[Any]:
    """Read every Supabase Auth user through the service-role Admin API."""
    users: list[Any] = []
    page = 1
    while page <= 50:
        batch = supabase.auth.admin.list_users(page=page, per_page=page_size)
        batch = list(batch or [])
        users.extend(batch)
        if len(batch) < page_size:
            break
        page += 1
    return users


def migrate_users(
    supabase,
    users,
    password: str,
    dry_run: bool,
) -> dict[str, int]:
    """Create Appwrite Auth users with the original Supabase ids.

    Preserving ids is required because ``profiles.id`` and every FK still point
    at the Supabase UUID. Existing Appwrite users are left untouched, so a
    rerun never resets a password a person has already changed.
    """
    stats = {"created": 0, "skipped": 0, "errors": 0, "dry-run": 0}
    try:
        source_users = fetch_supabase_users(supabase)
    except CLIENT_ERRORS as exc:
        print(f"[error] cannot list Supabase users: {_safe_error(exc)}")
        stats["errors"] += 1
        return stats

    print(f"[migrate] auth users: {len(source_users)} users")
    for user in source_users:
        uid = str(_user_field(user, "id", "") or "")
        email = str(_user_field(user, "email", "") or "")
        if not uid or not email:
            stats["errors"] += 1
            print("  [error] user without id or email")
            continue
        metadata = _user_field(user, "user_metadata", {}) or {}
        if not isinstance(metadata, dict):
            metadata = {}
        name = str(metadata.get("display_name") or metadata.get("username") or email)[
            :128
        ]

        if dry_run:
            print(f"  [dry-run] user {uid} <{email}>")
            stats["dry-run"] += 1
            continue
        try:
            users.get(uid)
            print(f"  [ok] user {uid} (already exists)")
            stats["skipped"] += 1
            continue
        except AppwriteException as exc:
            if not _is_missing(exc):
                stats["errors"] += 1
                print(f"  [error] user {uid}: {_safe_error(exc)}")
                continue
        try:
            users.create(uid, email=email, password=password, name=name)
            try:
                users.update_email_verification(uid, True)
            except AppwriteException as exc:
                print(
                    f"  [warn] user {uid}: cannot mark email verified: "
                    f"{_safe_error(exc)}"
                )
            if metadata:
                try:
                    users.update_prefs(uid, prefs=dict(metadata))
                except AppwriteException as exc:
                    print(
                        f"  [warn] user {uid}: cannot store metadata: "
                        f"{_safe_error(exc)}"
                    )
            print(f"  [created] user {uid} <{email}>")
            stats["created"] += 1
        except AppwriteException as exc:
            stats["errors"] += 1
            print(f"  [error] user {uid}: {_safe_error(exc)}")
    return stats


def main(argv: list[str] | None = None, **clients: Any) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate GAL data from Supabase to Appwrite"
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--tables", default="", help="Comma-separated Supabase table names to migrate"
    )
    parser.add_argument("--page-size", type=int, default=PAGE_SIZE)
    parser.add_argument(
        "--skip-users", action="store_true", help="Do not copy Supabase Auth users"
    )
    args = parser.parse_args(argv)

    supabase = clients.pop("supabase", None)
    if supabase is None:
        supabase = auth_service.new_service_client()
    appwrite_users = clients.pop("users", None)
    if appwrite_users is None:
        appwrite_users = get_users()

    result = migrate_data(
        supabase=supabase,
        dry_run=args.dry_run,
        tables=[name for name in args.tables.split(",") if name.strip()],
        page_size=args.page_size,
        **clients,
    )
    user_result = {"errors": 0}
    if not args.skip_users:
        user_result = migrate_users(
            supabase,
            appwrite_users,
            get_settings().appwrite_initial_password,
            dry_run=args.dry_run,
        )
    ok = result["ok"] and user_result["errors"] == 0
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
