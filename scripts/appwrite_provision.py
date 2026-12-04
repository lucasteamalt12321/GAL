"""Provision Appwrite database schema for GAL.

The schema follows the real SQL schema in ``migrations/*.sql``: attribute names
match the PostgreSQL column names, and timestamp defaults are intentionally
left to the application/migration layer (Appwrite has no ``default now()``).

Creates the database, collections, attributes, indexes and the private
``proofs`` storage bucket. Idempotent: existing objects (including 409
responses) are treated as success.

Usage:
    python -m scripts.appwrite_provision
    python -m scripts.appwrite_provision --dry-run
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass, field
from typing import Any

from app.config import get_settings
from app.database.appwrite import get_databases, get_storage

try:
    from appwrite.exception import AppwriteException
except Exception as exc:  # pragma: no cover
    raise SystemExit(f"Appwrite SDK is required: {exc}") from exc


BUCKET_ID = "proofs"
BUCKET_NAME = "Proofs"
COUNTER_COLLECTION = "id_counters"

# Only the server API key may touch these collections/documents. Never grant
# Role.users() here: RLS-equivalent access is enforced server-side.
COLLECTION_PERMISSIONS: list[str] = []
BUCKET_PERMISSIONS: list[str] = []


@dataclass
class Attr:
    kind: str
    key: str
    required: bool = False
    default: Any = None
    size: int = 255
    enum: list[str] = field(default_factory=list)
    array: bool = False
    min: int | float | None = None
    max: int | float | None = None


@dataclass
class Index:
    key: str
    type: str
    attributes: list[str]
    orders: list[str] | None = None


@dataclass
class Collection:
    id: str
    name: str
    attributes: list[Attr]
    indexes: list[Index] = field(default_factory=list)
    permissions: list[str] | None = None

    @property
    def effective_permissions(self) -> list[str]:
        return (
            list(self.permissions)
            if self.permissions is not None
            else list(COLLECTION_PERMISSIONS)
        )


# Attribute names are the exact SQL column names. Optional attributes with
# defaults are not required: Appwrite applies the default on insert.
COLLECTIONS: list[Collection] = [
    Collection(
        id="profiles",
        name="profiles",
        attributes=[
            Attr("string", "id", True, size=36),
            Attr("string", "username", True, size=64),
            Attr("string", "display_name", False, size=128),
            Attr("string", "avatar_url", False, size=1024),
            Attr(
                "enum",
                "role",
                False,
                default="user",
                enum=["user", "moderator", "admin"],
            ),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_profiles_id", "unique", ["id"]),
            Index("uq_profiles_username", "unique", ["username"]),
            Index("idx_profiles_role", "key", ["role"]),
        ],
    ),
    Collection(
        id="categories",
        name="categories",
        attributes=[
            Attr("integer", "id", True),
            Attr("string", "name", True, size=128),
            Attr("string", "slug", True, size=128),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_categories_id", "unique", ["id"]),
            Index("uq_categories_name", "unique", ["name"]),
            Index("uq_categories_slug", "unique", ["slug"]),
        ],
    ),
    Collection(
        id="achievements",
        name="achievements",
        attributes=[
            Attr("integer", "id", True),
            Attr("string", "title", True, size=255),
            # Appwrite caps the total string size of all columns per table
            # (observed ~16 KB). Real Supabase maxima are 264/324 chars, so
            # 4 KB each keeps wide headroom while staying under the cap.
            Attr("string", "description", False, default="", size=4096),
            Attr("string", "requirements", False, default="", size=4096),
            Attr("integer", "category_id", False),
            Attr("string", "creator_id", True, size=36),
            Attr(
                "enum",
                "status",
                False,
                default="pending",
                enum=["pending", "published", "rejected", "deleted"],
            ),
            Attr(
                "enum",
                "ranking_status",
                False,
                default="unknown",
                enum=["unknown", "ranked"],
            ),
            Attr("float", "average_position", False),
            Attr("integer", "rank", False),
            Attr("float", "rank_order", False),
            Attr("integer", "evaluation_count", False, default=0),
            Attr("float", "bt_strength", False),
            Attr("float", "bt_rating", False),
            Attr("integer", "bt_comparisons", False, default=0),
            Attr("datetime", "bt_updated_at", False),
            Attr("float", "bt_rating_se", False),
            Attr("float", "bt_rating_ci_low", False),
            Attr("float", "bt_rating_ci_high", False),
            Attr("datetime", "created_at", False),
            Attr("datetime", "updated_at", False),
        ],
        indexes=[
            Index("uq_achievements_id", "unique", ["id"]),
            Index("idx_achievements_status", "key", ["status"]),
            Index("idx_achievements_category", "key", ["category_id"]),
            Index("idx_achievements_creator", "key", ["creator_id"]),
            Index("idx_achievements_rank", "key", ["rank"]),
            Index("idx_achievements_bt_strength", "key", ["bt_strength"]),
        ],
    ),
    Collection(
        id="achievement_completions",
        name="achievement_completions",
        attributes=[
            Attr("integer", "id", True),
            Attr("integer", "achievement_id", True),
            Attr("string", "user_id", True, size=36),
            Attr(
                "enum",
                "status",
                False,
                default="pending",
                enum=["pending", "approved", "rejected"],
            ),
            Attr("datetime", "created_at", False),
            Attr("datetime", "approved_at", False),
            Attr("integer", "requested_harder_count", False, default=0),
            Attr("boolean", "proofs_visible", False, default=True),
            Attr("string", "comment", False, size=2000),
            Attr("integer", "submission_attempt", False, default=1),
        ],
        indexes=[
            Index("uq_completions_id", "unique", ["id"]),
            Index("uq_completion_pair", "unique", ["achievement_id", "user_id"]),
            Index("idx_completions_user", "key", ["user_id"]),
            Index("idx_completions_status", "key", ["status"]),
            Index("idx_completions_achievement", "key", ["achievement_id"]),
        ],
    ),
    Collection(
        id="proofs",
        name="proofs",
        attributes=[
            Attr("integer", "id", True),
            Attr("integer", "completion_id", True),
            Attr("string", "storage_path", True, size=1024),
            Attr(
                "enum",
                "proof_type",
                False,
                default="other",
                enum=["video", "image", "link", "document", "other"],
            ),
            Attr("string", "description", False, default="", size=2000),
            Attr("datetime", "created_at", False),
            Attr("string", "content_hash", False, size=128),
        ],
        indexes=[
            Index("uq_proofs_id", "unique", ["id"]),
            Index("idx_proofs_completion", "key", ["completion_id"]),
            Index("idx_proofs_hash", "key", ["content_hash"]),
        ],
    ),
    Collection(
        id="evaluations",
        name="evaluations",
        attributes=[
            Attr("integer", "id", True),
            Attr("integer", "achievement_id", True),
            Attr("string", "user_id", True, size=36),
            Attr("float", "position", True),
            Attr("boolean", "locked", False, default=False),
            Attr("datetime", "created_at", False),
            Attr("datetime", "updated_at", False),
        ],
        indexes=[
            Index("uq_evaluations_id", "unique", ["id"]),
            Index("uq_eval_pair", "unique", ["achievement_id", "user_id"]),
            Index("idx_eval_achievement", "key", ["achievement_id"]),
            Index("idx_eval_user", "key", ["user_id"]),
        ],
    ),
    Collection(
        id="moderation_reviews",
        name="moderation_reviews",
        attributes=[
            Attr("integer", "id", True),
            Attr("integer", "completion_id", False),
            Attr("integer", "achievement_id", False),
            Attr("string", "moderator_id", True, size=36),
            Attr("enum", "decision", True, enum=["approved", "rejected"]),
            Attr("string", "reason", False, default="", size=5000),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_reviews_id", "unique", ["id"]),
            Index("idx_reviews_completion", "key", ["completion_id"]),
            Index("idx_reviews_achievement", "key", ["achievement_id"]),
            Index("idx_reviews_moderator", "key", ["moderator_id"]),
        ],
    ),
    Collection(
        id="reports",
        name="reports",
        attributes=[
            Attr("integer", "id", True),
            Attr("integer", "achievement_id", True),
            Attr("string", "reporter_id", True, size=36),
            Attr("string", "reason", True, size=2000),
            Attr("string", "description", False, default="", size=5000),
            Attr(
                "enum",
                "status",
                False,
                default="pending",
                enum=["pending", "accepted", "rejected"],
            ),
            Attr("datetime", "created_at", False),
            Attr("datetime", "resolved_at", False),
            Attr("string", "resolved_by", False, size=36),
            Attr("string", "resolution_reason", False, size=5000),
        ],
        indexes=[
            Index("uq_reports_id", "unique", ["id"]),
            Index("idx_reports_achievement", "key", ["achievement_id"]),
            Index("idx_reports_reporter", "key", ["reporter_id"]),
            Index("idx_reports_status", "key", ["status"]),
        ],
    ),
    Collection(
        id="external_identities",
        name="external_identities",
        attributes=[
            Attr("integer", "id", True),
            Attr("string", "provider", True, size=64),
            Attr("string", "subject", True, size=255),
            Attr("string", "profile_id", True, size=36),
            Attr("string", "lthub_login", False, size=255),
            Attr("boolean", "password_synced", False, default=False),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_identity_id", "unique", ["id"]),
            Index("uq_identity_provider", "unique", ["provider", "subject"]),
            Index("idx_identity_profile", "key", ["profile_id"]),
        ],
    ),
    Collection(
        id="oauth_codes",
        name="oauth_codes",
        attributes=[
            Attr("string", "code_hash", True, size=255),
            Attr("string", "client_id", True, size=64),
            Attr("string", "profile_id", True, size=36),
            Attr("string", "redirect_uri", True, size=1024),
            Attr("string", "code_challenge", True, size=255),
            Attr("integer", "expires_at", True),
            Attr("integer", "used_at", False),
        ],
        indexes=[
            Index("uq_oauth_code_hash", "unique", ["code_hash"]),
            Index("idx_oauth_code_expires", "key", ["expires_at"]),
            Index("idx_oauth_code_profile", "key", ["profile_id"]),
        ],
    ),
    Collection(
        id="oauth_tokens",
        name="oauth_tokens",
        attributes=[
            Attr("string", "token_hash", True, size=255),
            Attr("string", "client_id", True, size=64),
            Attr("string", "profile_id", True, size=36),
            Attr("integer", "created_at", True),
            Attr("integer", "expires_at", True),
            Attr("integer", "revoked_at", False),
        ],
        indexes=[
            Index("uq_oauth_token_hash", "unique", ["token_hash"]),
            Index("idx_oauth_token_profile", "key", ["profile_id"]),
            Index("idx_oauth_token_expires", "key", ["expires_at"]),
        ],
    ),
    Collection(
        id="top5_applications",
        name="top5_applications",
        attributes=[
            Attr("integer", "id", True),
            Attr("integer", "achievement_id", True),
            Attr("string", "applicant_id", True, size=36),
            Attr("integer", "proposed_position", True),
            Attr("string", "justification", False, default="", size=4000),
            Attr("string", "evidence_url", False, size=2000),
            Attr("string", "evidence_note", False, default="", size=1000),
            Attr(
                "enum",
                "status",
                False,
                default="pending",
                enum=[
                    "pending",
                    "expert_review",
                    "approved",
                    "rejected",
                    "converted",
                    "cancelled",
                ],
            ),
            Attr("string", "decided_by", False, size=36),
            Attr("datetime", "decided_at", False),
            Attr("string", "decision_reason", False, default="", size=2000),
            Attr("datetime", "converted_at", False),
            Attr("datetime", "created_at", False),
            Attr("datetime", "updated_at", False),
            Attr("integer", "completion_id", False),
        ],
        indexes=[
            Index("uq_top5_app_id", "unique", ["id"]),
            Index("idx_top5_achievement", "key", ["achievement_id"]),
            Index("idx_top5_status", "key", ["status"]),
            Index("idx_top5_applicant", "key", ["applicant_id"]),
            Index("idx_top5_completion", "key", ["completion_id"]),
        ],
    ),
    Collection(
        id="top5_evaluations",
        name="top5_evaluations",
        attributes=[
            Attr("integer", "id", True),
            Attr("integer", "application_id", True),
            Attr("string", "evaluator_id", True, size=36),
            Attr("enum", "evaluator_type", True, enum=["moderator", "expert"]),
            Attr("integer", "estimated_position", True),
            Attr("string", "note", False, default="", size=2000),
            Attr("datetime", "created_at", False),
            Attr("datetime", "updated_at", False),
        ],
        indexes=[
            Index("uq_top5_eval_id", "unique", ["id"]),
            Index("uq_top5_eval_pair", "unique", ["application_id", "evaluator_id"]),
            Index("idx_top5_eval_application", "key", ["application_id"]),
            Index("idx_top5_eval_evaluator", "key", ["evaluator_id"]),
        ],
    ),
    Collection(
        id="top5_expert_requests",
        name="top5_expert_requests",
        attributes=[
            Attr("integer", "id", True),
            Attr("integer", "application_id", True),
            Attr("string", "expert_id", True, size=36),
            Attr("string", "invited_by", True, size=36),
            Attr(
                "enum",
                "status",
                False,
                default="pending",
                enum=["pending", "submitted", "declined"],
            ),
            Attr("string", "note", False, default="", size=1000),
            Attr("datetime", "created_at", False),
            Attr("datetime", "responded_at", False),
        ],
        indexes=[
            Index("uq_top5_req_id", "unique", ["id"]),
            Index("uq_top5_req_pair", "unique", ["application_id", "expert_id"]),
            Index("idx_top5_req_expert", "key", ["expert_id", "status"]),
        ],
    ),
    Collection(
        id="top5_events",
        name="top5_events",
        attributes=[
            Attr("integer", "id", True),
            Attr("integer", "application_id", True),
            Attr("string", "actor_id", False, size=36),
            Attr("string", "event_type", True, size=64),
            Attr("string", "payload", False, default="{}", size=10000),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_top5_event_id", "unique", ["id"]),
            Index("idx_top5_event_app", "key", ["application_id", "created_at"]),
        ],
    ),
    Collection(
        id="achievement_temporary_ratings",
        name="achievement_temporary_ratings",
        attributes=[
            Attr("integer", "achievement_id", True),
            Attr("integer", "application_id", True),
            Attr("float", "strength", True),
            Attr("float", "rating", True),
            Attr("integer", "evaluator_count", False, default=0),
            Attr("integer", "ordinary_evaluation_count", False, default=0),
            Attr("datetime", "computed_at", False),
        ],
        indexes=[
            Index("uq_temp_rating_ach", "unique", ["achievement_id"]),
            Index("idx_temp_rating_app", "key", ["application_id"]),
        ],
    ),
    Collection(
        id="submission_fingerprints",
        name="submission_fingerprints",
        attributes=[
            Attr("integer", "id", True),
            Attr("string", "submission_type", True, size=64),
            Attr("string", "submitter_id", True, size=36),
            Attr("string", "fingerprint", True, size=128),
            Attr("integer", "submission_id", True),
            Attr("integer", "first_attempt_no", False, default=1),
            Attr("integer", "last_attempt_no", False, default=1),
            Attr("string", "canonical_payload", False, default="{}", size=10000),
            Attr("datetime", "created_at", False),
            Attr("datetime", "updated_at", False),
        ],
        indexes=[
            Index("uq_fingerprint_id", "unique", ["id"]),
            Index(
                "uq_submission_fingerprint",
                "unique",
                ["submission_type", "submitter_id", "fingerprint"],
            ),
            Index(
                "idx_fingerprint_submission",
                "key",
                ["submission_type", "submission_id"],
            ),
        ],
    ),
    # Auto-increment replacement: one document per collection, doc id = collection
    # name, next_value = max(existing numeric id) + 1 after the data migration.
    Collection(
        id=COUNTER_COLLECTION,
        name=COUNTER_COLLECTION,
        attributes=[
            Attr("integer", "next_value", False, default=1),
        ],
    ),
]


def _code(exc: AppwriteException | Exception) -> int | None:
    return getattr(exc, "code", None)


def _is_missing(exc: AppwriteException | Exception) -> bool:
    return _code(exc) == 404


def _is_conflict(exc: AppwriteException | Exception) -> bool:
    return _code(exc) == 409


def _safe_error(exc: AppwriteException | Exception) -> str:
    """Error text without request headers, tokens or other secrets."""
    code = _code(exc)
    suffix = f" (code={code})" if code is not None else ""
    return f"{type(exc).__name__}{suffix}"


def _wait_attr(
    databases, db_id: str, coll_id: str, key: str, timeout: float = 60.0
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            attr = databases.get_attribute(db_id, coll_id, key)
            status = (
                attr.get("status", "available")
                if isinstance(attr, dict)
                else getattr(attr, "status", "available")
            )
            if status == "available":
                return
            if status == "failed":
                raise RuntimeError(f"Attribute {coll_id}.{key} failed to build")
        except AppwriteException as exc:
            if not _is_missing(exc):
                raise
        time.sleep(0.2)
    raise TimeoutError(f"Attribute {coll_id}.{key} not available after {timeout}s")


def ensure_bucket(storage, bucket_id: str, dry_run: bool) -> None:
    try:
        storage.get_bucket(bucket_id)
        print(f"[ok] bucket {bucket_id}")
        return
    except AppwriteException as exc:
        if not _is_missing(exc):
            raise
    if dry_run:
        print(f"[dry-run] create private bucket {bucket_id}")
        return
    try:
        storage.create_bucket(
            bucket_id,
            BUCKET_NAME,
            permissions=list(BUCKET_PERMISSIONS),
            file_security=False,
        )
        print(f"[created] private bucket {bucket_id}")
    except AppwriteException as exc:
        if not _is_conflict(exc):
            raise
        print(f"[ok] bucket {bucket_id} (already exists)")


def ensure_database(databases, db_id: str, dry_run: bool) -> None:
    try:
        databases.get(db_id)
        print(f"[ok] database {db_id}")
        return
    except AppwriteException as exc:
        if not _is_missing(exc):
            raise
    if dry_run:
        print(f"[dry-run] create database {db_id}")
        return
    try:
        databases.create(db_id, "GAL")
        print(f"[created] database {db_id}")
    except AppwriteException as exc:
        if not _is_conflict(exc):
            raise
        print(f"[ok] database {db_id} (already exists)")


def ensure_collection(databases, db_id: str, coll: Collection, dry_run: bool) -> None:
    try:
        databases.get_collection(db_id, coll.id)
        print(f"[ok] collection {coll.id}")
        return
    except AppwriteException as exc:
        if not _is_missing(exc):
            raise
    if dry_run:
        print(f"[dry-run] create collection {coll.id}")
        return
    try:
        databases.create_collection(
            db_id,
            coll.id,
            coll.name,
            permissions=coll.effective_permissions,
            document_security=False,
        )
        print(f"[created] collection {coll.id}")
    except AppwriteException as exc:
        if not _is_conflict(exc):
            raise
        print(f"[ok] collection {coll.id} (already exists)")


def _update_attribute_required(databases, db_id: str, coll_id: str, attr: Attr) -> None:
    """Приводит ``required`` существующего атрибута к декларации.

    Appwrite не меняет схему при повторном provision, поэтому расхождение
    (например, ``top5_applications.evidence_url`` после миграции 031) нужно
    исправлять явно.
    """
    kwargs = {
        "database_id": db_id,
        "collection_id": coll_id,
        "key": attr.key,
        "required": attr.required,
    }
    if attr.kind == "string":
        databases.update_string_attribute(
            **kwargs, default=attr.default, size=attr.size
        )
    elif attr.kind == "integer":
        databases.update_integer_attribute(
            **kwargs, default=attr.default, min=attr.min, max=attr.max
        )
    elif attr.kind == "float":
        databases.update_float_attribute(
            **kwargs, default=attr.default, min=attr.min, max=attr.max
        )
    elif attr.kind == "boolean":
        databases.update_boolean_attribute(**kwargs, default=attr.default)
    elif attr.kind == "enum":
        databases.update_enum_attribute(
            **kwargs, elements=attr.enum, default=attr.default
        )
    elif attr.kind == "datetime":
        databases.update_datetime_attribute(**kwargs, default=None)
    else:
        raise ValueError(f"Unsupported attribute kind: {attr.kind}")


def ensure_attribute(
    databases, db_id: str, coll_id: str, attr: Attr, dry_run: bool
) -> None:
    try:
        existing = databases.get_attribute(db_id, coll_id, attr.key)
    except AppwriteException as exc:
        if not _is_missing(exc):
            raise
    else:
        current_required = (
            existing.get("required")
            if isinstance(existing, dict)
            else getattr(existing, "required", None)
        )
        if current_required is not None and current_required != attr.required:
            if dry_run:
                print(
                    f"  [dry-run] attr {coll_id}.{attr.key} required "
                    f"{current_required} -> {attr.required}"
                )
            else:
                _update_attribute_required(databases, db_id, coll_id, attr)
                print(f"  [updated] attr {coll_id}.{attr.key} required={attr.required}")
                _wait_attr(databases, db_id, coll_id, attr.key)
        else:
            print(f"  [ok] attr {coll_id}.{attr.key}")
        return
    if dry_run:
        print(f"  [dry-run] attr {coll_id}.{attr.key} ({attr.kind})")
        return

    kwargs = {
        "database_id": db_id,
        "collection_id": coll_id,
        "key": attr.key,
        "required": attr.required,
    }
    try:
        if attr.kind == "string":
            databases.create_string_attribute(
                **kwargs, size=attr.size, default=attr.default, array=attr.array
            )
        elif attr.kind == "integer":
            databases.create_integer_attribute(
                **kwargs,
                min=attr.min,
                max=attr.max,
                default=attr.default,
                array=attr.array,
            )
        elif attr.kind == "float":
            databases.create_float_attribute(
                **kwargs,
                min=attr.min,
                max=attr.max,
                default=attr.default,
                array=attr.array,
            )
        elif attr.kind == "boolean":
            databases.create_boolean_attribute(
                **kwargs, default=attr.default, array=attr.array
            )
        elif attr.kind == "enum":
            databases.create_enum_attribute(
                **kwargs, elements=attr.enum, default=attr.default, array=attr.array
            )
        elif attr.kind == "datetime":
            # No default: Appwrite cannot express DEFAULT now().
            databases.create_datetime_attribute(
                **kwargs, default=None, array=attr.array
            )
        else:
            raise ValueError(f"Unsupported attribute kind: {attr.kind}")
    except AppwriteException as exc:
        if not _is_conflict(exc):
            raise
        print(f"  [ok] attr {coll_id}.{attr.key} (already exists)")
        return
    print(f"  [created] attr {coll_id}.{attr.key}")
    _wait_attr(databases, db_id, coll_id, attr.key)


def ensure_index(
    databases, db_id: str, coll_id: str, index: Index, dry_run: bool
) -> None:
    try:
        databases.get_index(db_id, coll_id, index.key)
        print(f"  [ok] index {coll_id}.{index.key}")
        return
    except AppwriteException as exc:
        if not _is_missing(exc):
            raise
    if dry_run:
        print(f"  [dry-run] index {coll_id}.{index.key}")
        return
    try:
        databases.create_index(
            db_id, coll_id, index.key, index.type, index.attributes, orders=index.orders
        )
        print(f"  [created] index {coll_id}.{index.key}")
    except AppwriteException as exc:
        if not _is_conflict(exc):
            raise
        print(f"  [ok] index {coll_id}.{index.key} (already exists)")


def provision(
    *,
    dry_run: bool = False,
    databases=None,
    storage=None,
    db_id: str | None = None,
    bucket_id: str | None = None,
) -> None:
    """Create the whole GAL schema; injected clients keep tests network-free."""
    settings = get_settings()
    target_db = db_id or settings.appwrite_database_id
    target_bucket = bucket_id or settings.appwrite_storage_bucket_id
    dbs = databases if databases is not None else get_databases()
    store = storage if storage is not None else get_storage()

    ensure_database(dbs, target_db, dry_run=dry_run)
    ensure_bucket(store, target_bucket, dry_run=dry_run)
    for coll in COLLECTIONS:
        ensure_collection(dbs, target_db, coll, dry_run=dry_run)
        for attr in coll.attributes:
            ensure_attribute(dbs, target_db, coll.id, attr, dry_run=dry_run)
        for index in coll.indexes:
            ensure_index(dbs, target_db, coll.id, index, dry_run=dry_run)
    print("Provisioning complete.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Provision Appwrite schema for GAL")
    parser.add_argument(
        "--dry-run", action="store_true", help="Print actions without calling Appwrite"
    )
    args = parser.parse_args(argv)
    try:
        provision(dry_run=args.dry_run)
    except AppwriteException as exc:
        print(f"Appwrite error: {_safe_error(exc)}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        print(f"Provision failed: {_safe_error(exc)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
