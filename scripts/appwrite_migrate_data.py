"""Migrate data from Supabase (Postgres) to Appwrite Databases.

Reads rows from Supabase using service role and upserts into Appwrite collections.
Run after `python -m scripts.appwrite_provision`.

Usage:
    python -m scripts.appwrite_migrate_data
    python -m scripts.appwrite_migrate_data --dry-run
    python -m scripts.appwrite_migrate_data --tables achievements,profiles
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from typing import Any

from app.config import get_settings
from app.database.appwrite import get_databases
from app.services import auth as auth_service

try:
    from appwrite.exception import AppwriteException
    from appwrite.id import ID
except Exception as exc:  # pragma: no cover
    raise SystemExit(f"Appwrite SDK is required: {exc}") from exc


# (supabase_table, appwrite_collection, pk_field, id_attr)
TABLE_MAP: list[tuple[str, str, str, str]] = [
    ("profiles", "profiles", "id", "user_id"),
    ("categories", "categories", "id", "category_id"),
    ("achievements", "achievements", "id", "achievement_id"),
    ("achievement_completions", "achievement_completions", "id", "completion_id"),
    ("proofs", "proofs", "id", "proof_id"),
    ("evaluations", "evaluations", "id", "evaluation_id"),
    ("moderation_reviews", "moderation_reviews", "id", "review_id"),
    ("reports", "reports", "id", "report_id"),
    ("external_identities", "external_identities", "id", "identity_id"),
    ("oauth_codes", "oauth_codes", "code", "code"),
    ("oauth_tokens", "oauth_tokens", "token", "token"),
    ("top5_applications", "top5_applications", "id", "application_id"),
    ("top5_evaluations", "top5_evaluations", "id", "evaluation_id"),
    ("top5_expert_requests", "top5_expert_requests", "id", "request_id"),
    ("top5_events", "top5_events", "id", "event_id"),
    ("achievement_temporary_ratings", "achievement_temporary_ratings", "achievement_id", "achievement_id"),
    ("submission_fingerprints", "submission_fingerprints", "id", "fingerprint_id"),
]

# Columns to skip or rename per table when copying.
SKIP_COLUMNS = {"id"}  # original id stored in id_attr


def _doc_id(pk_value: Any, table: str) -> str:
    raw = str(pk_value)
    # Appwrite documentId: max 36 chars, a-zA-Z0-9._-
    clean = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in raw)
    if not clean:
        clean = ID.unique()
    if len(clean) > 36:
        clean = clean[:36]
    return clean


def _normalize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict) or isinstance(value, list):
        return json.dumps(value, ensure_ascii=False)
    return value


def _row_to_data(row: dict[str, Any], pk_field: str, id_attr: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for key, value in row.items():
        if key == pk_field:
            data[id_attr] = value
            continue
        if key in SKIP_COLUMNS:
            continue
        data[key] = _normalize_value(value)
    # Ensure id_attr present
    if id_attr not in data and pk_field in row:
        data[id_attr] = row[pk_field]
    return data


def fetch_all_rows(supabase, table: str, page_size: int = 500) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        res = supabase.table(table).select("*").range(offset, offset + page_size - 1).execute()
        batch = res.data or []
        rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return rows


def upsert_document(databases, db_id: str, collection: str, doc_id: str, data: dict[str, Any], dry_run: bool) -> str:
    if dry_run:
        return "dry-run"
    try:
        databases.get_document(db_id, collection, doc_id)
        databases.update_document(db_id, collection, doc_id, data=data)
        return "updated"
    except AppwriteException as exc:
        if exc.code != 404:
            raise
    databases.create_document(db_id, collection, doc_id, data=data, permissions=[
        # Server-managed; API key bypasses permissions, but keep sane defaults.
    ])
    return "created"


def migrate_table(supabase, databases, db_id: str, table: str, collection: str, pk_field: str, id_attr: str, dry_run: bool) -> dict[str, int]:
    stats = {"created": 0, "updated": 0, "errors": 0, "dry-run": 0}
    try:
        rows = fetch_all_rows(supabase, table)
    except Exception as exc:
        print(f"[skip] {table}: cannot read from Supabase: {exc}")
        stats["errors"] += 1
        return stats

    print(f"[migrate] {table} -> {collection}: {len(rows)} rows")
    for row in rows:
        pk = row.get(pk_field)
        if pk is None:
            stats["errors"] += 1
            continue
        doc_id = _doc_id(pk, table)
        data = _row_to_data(row, pk_field, id_attr)
        try:
            result = upsert_document(databases, db_id, collection, doc_id, data, dry_run)
            stats[result] = stats.get(result, 0) + 1
        except AppwriteException as exc:
            stats["errors"] += 1
            print(f"  [error] {table} {pk}: {exc}")
        except Exception as exc:
            stats["errors"] += 1
            print(f"  [error] {table} {pk}: {exc}")
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate GAL data from Supabase to Appwrite")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--tables", default="", help="Comma-separated Supabase table names to migrate")
    args = parser.parse_args()

    settings = get_settings()
    db_id = settings.appwrite_database_id
    selected = {t.strip() for t in args.tables.split(",") if t.strip()}

    supabase = auth_service.new_service_client()
    databases = get_databases()

    total = {"created": 0, "updated": 0, "errors": 0, "dry-run": 0}
    for table, collection, pk_field, id_attr in TABLE_MAP:
        if selected and table not in selected:
            continue
        stats = migrate_table(supabase, databases, db_id, table, collection, pk_field, id_attr, args.dry_run)
        for k, v in stats.items():
            total[k] = total.get(k, 0) + v

    print("Migration complete:", total)
    return 0 if total.get("errors", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
