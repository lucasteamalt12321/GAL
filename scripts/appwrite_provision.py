"""Provision Appwrite database schema for GAL.

Creates database, collections, attributes, and indexes mirroring the current
Supabase/Postgres schema. Idempotent: existing resources are skipped.

Usage:
    python -m scripts.appwrite_provision
    python -m scripts.appwrite_provision --dry-run
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass, field

from app.config import get_settings
from app.database.appwrite import get_databases

try:
    from appwrite.exception import AppwriteException
    from appwrite.id import ID
    from appwrite.permission import Permission
    from appwrite.role import Role
except Exception as exc:  # pragma: no cover
    raise SystemExit(f"Appwrite SDK is required: {exc}") from exc


@dataclass
class Attr:
    kind: str
    key: str
    required: bool = False
    default: object = None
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


# Server-side access through API key; keep collection permissions restrictive.
SERVER_PERMS = [
    Permission.read(Role.users()),
    Permission.create(Role.users()),
    Permission.update(Role.users()),
    Permission.delete(Role.users()),
]


COLLECTIONS: list[Collection] = [
    Collection(
        id="profiles",
        name="profiles",
        attributes=[
            Attr("string", "user_id", True, size=36),
            Attr("string", "username", True, size=64),
            Attr("string", "display_name", False, size=128),
            Attr("string", "avatar_url", False, size=1024),
            Attr("enum", "role", True, default="user", enum=["user", "moderator", "admin"]),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_profiles_user_id", "unique", ["user_id"]),
            Index("uq_profiles_username", "unique", ["username"]),
            Index("idx_profiles_role", "key", ["role"]),
        ],
    ),
    Collection(
        id="categories",
        name="categories",
        attributes=[
            Attr("integer", "category_id", True),
            Attr("string", "name", True, size=128),
            Attr("string", "slug", True, size=128),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_categories_id", "unique", ["category_id"]),
            Index("uq_categories_name", "unique", ["name"]),
            Index("uq_categories_slug", "unique", ["slug"]),
        ],
    ),
    Collection(
        id="achievements",
        name="achievements",
        attributes=[
            Attr("integer", "achievement_id", True),
            Attr("string", "title", True, size=255),
            Attr("string", "description", False, default="", size=10000),
            Attr("string", "requirements", False, default="", size=10000),
            Attr("integer", "category_id", False),
            Attr("string", "creator_id", True, size=36),
            Attr("enum", "status", True, default="pending", enum=["pending", "published", "rejected", "deleted"]),
            Attr("enum", "ranking_status", True, default="unknown", enum=["unknown", "ranked"]),
            Attr("float", "average_position", False),
            Attr("integer", "rank", False),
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
            Index("uq_achievements_id", "unique", ["achievement_id"]),
            Index("idx_achievements_status", "key", ["status"]),
            Index("idx_achievements_category", "key", ["category_id"]),
            Index("idx_achievements_creator", "key", ["creator_id"]),
            Index("idx_achievements_rank", "key", ["rank"]),
        ],
    ),
    Collection(
        id="achievement_completions",
        name="achievement_completions",
        attributes=[
            Attr("integer", "completion_id", True),
            Attr("integer", "achievement_id", True),
            Attr("string", "user_id", True, size=36),
            Attr("enum", "status", True, default="pending", enum=["pending", "approved", "rejected"]),
            Attr("datetime", "created_at", False),
            Attr("datetime", "approved_at", False),
            Attr("integer", "requested_harder_count", False, default=0),
            Attr("boolean", "proofs_visible", False, default=True),
            Attr("string", "comment", False, size=2000),
            Attr("integer", "submission_attempt", False, default=1),
        ],
        indexes=[
            Index("uq_completions_id", "unique", ["completion_id"]),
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
            Attr("integer", "proof_id", True),
            Attr("integer", "completion_id", True),
            Attr("string", "storage_path", True, size=1024),
            Attr("enum", "proof_type", True, default="other", enum=["video", "image", "link", "document", "other"]),
            Attr("string", "description", False, default="", size=2000),
            Attr("datetime", "created_at", False),
            Attr("string", "content_hash", False, size=128),
        ],
        indexes=[
            Index("uq_proofs_id", "unique", ["proof_id"]),
            Index("idx_proofs_completion", "key", ["completion_id"]),
            Index("idx_proofs_hash", "key", ["content_hash"]),
        ],
    ),
    Collection(
        id="evaluations",
        name="evaluations",
        attributes=[
            Attr("integer", "evaluation_id", True),
            Attr("integer", "achievement_id", True),
            Attr("string", "user_id", True, size=36),
            Attr("float", "position", True),
            Attr("boolean", "locked", False, default=False),
            Attr("datetime", "created_at", False),
            Attr("datetime", "updated_at", False),
        ],
        indexes=[
            Index("uq_evaluations_id", "unique", ["evaluation_id"]),
            Index("uq_eval_pair", "unique", ["achievement_id", "user_id"]),
            Index("idx_eval_achievement", "key", ["achievement_id"]),
            Index("idx_eval_user", "key", ["user_id"]),
        ],
    ),
    Collection(
        id="moderation_reviews",
        name="moderation_reviews",
        attributes=[
            Attr("integer", "review_id", True),
            Attr("integer", "completion_id", False),
            Attr("integer", "achievement_id", False),
            Attr("string", "moderator_id", True, size=36),
            Attr("enum", "decision", True, enum=["approved", "rejected"]),
            Attr("string", "reason", False, default="", size=5000),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_reviews_id", "unique", ["review_id"]),
            Index("idx_reviews_completion", "key", ["completion_id"]),
            Index("idx_reviews_achievement", "key", ["achievement_id"]),
            Index("idx_reviews_moderator", "key", ["moderator_id"]),
        ],
    ),
    Collection(
        id="reports",
        name="reports",
        attributes=[
            Attr("integer", "report_id", True),
            Attr("integer", "achievement_id", True),
            Attr("string", "reporter_id", True, size=36),
            Attr("string", "reason", True, size=2000),
            Attr("string", "description", False, default="", size=5000),
            Attr("enum", "status", True, default="pending", enum=["pending", "accepted", "rejected"]),
            Attr("datetime", "created_at", False),
            Attr("datetime", "resolved_at", False),
            Attr("string", "resolved_by", False, size=36),
            Attr("string", "resolution_reason", False, size=5000),
        ],
        indexes=[
            Index("uq_reports_id", "unique", ["report_id"]),
            Index("idx_reports_achievement", "key", ["achievement_id"]),
            Index("idx_reports_reporter", "key", ["reporter_id"]),
            Index("idx_reports_status", "key", ["status"]),
        ],
    ),
    Collection(
        id="external_identities",
        name="external_identities",
        attributes=[
            Attr("integer", "identity_id", True),
            Attr("string", "user_id", True, size=36),
            Attr("string", "provider", True, size=64),
            Attr("string", "provider_user_id", True, size=255),
            Attr("string", "lthub_login", False, size=255),
            Attr("boolean", "password_synced", False, default=False),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_identity_id", "unique", ["identity_id"]),
            Index("uq_identity_provider", "unique", ["provider", "provider_user_id"]),
            Index("idx_identity_user", "key", ["user_id"]),
        ],
    ),
    Collection(
        id="oauth_codes",
        name="oauth_codes",
        attributes=[
            Attr("string", "code", True, size=255),
            Attr("string", "client_id", True, size=64),
            Attr("string", "user_id", True, size=36),
            Attr("string", "redirect_uri", True, size=1024),
            Attr("string", "code_challenge", True, size=255),
            Attr("string", "scope", False, default="", size=255),
            Attr("datetime", "expires_at", True),
            Attr("boolean", "used", False, default=False),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_oauth_code", "unique", ["code"]),
            Index("idx_oauth_code_expires", "key", ["expires_at"]),
        ],
    ),
    Collection(
        id="oauth_tokens",
        name="oauth_tokens",
        attributes=[
            Attr("string", "token", True, size=512),
            Attr("string", "client_id", True, size=64),
            Attr("string", "user_id", True, size=36),
            Attr("string", "scope", False, default="", size=255),
            Attr("datetime", "expires_at", True),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_oauth_token", "unique", ["token"]),
            Index("idx_oauth_token_user", "key", ["user_id"]),
            Index("idx_oauth_token_expires", "key", ["expires_at"]),
        ],
    ),
    Collection(
        id="top5_applications",
        name="top5_applications",
        attributes=[
            Attr("integer", "application_id", True),
            Attr("integer", "achievement_id", True),
            Attr("string", "applicant_id", True, size=36),
            Attr("integer", "completion_id", False),
            Attr("integer", "requested_place", True),
            Attr("string", "justification", False, default="", size=5000),
            Attr("string", "evidence_url", False, size=1024),
            Attr("enum", "status", True, default="pending", enum=["pending", "approved", "approved_top5", "rejected", "cancelled"]),
            Attr("datetime", "created_at", False),
            Attr("datetime", "resolved_at", False),
            Attr("string", "resolved_by", False, size=36),
            Attr("string", "resolution_reason", False, size=5000),
            Attr("integer", "resolved_place", False),
        ],
        indexes=[
            Index("uq_top5_app_id", "unique", ["application_id"]),
            Index("idx_top5_achievement", "key", ["achievement_id"]),
            Index("idx_top5_status", "key", ["status"]),
        ],
    ),
    Collection(
        id="top5_evaluations",
        name="top5_evaluations",
        attributes=[
            Attr("integer", "evaluation_id", True),
            Attr("integer", "application_id", True),
            Attr("string", "user_id", True, size=36),
            Attr("integer", "place", True),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_top5_eval_id", "unique", ["evaluation_id"]),
            Index("uq_top5_eval_pair", "unique", ["application_id", "user_id"]),
        ],
    ),
    Collection(
        id="top5_expert_requests",
        name="top5_expert_requests",
        attributes=[
            Attr("integer", "request_id", True),
            Attr("integer", "application_id", True),
            Attr("string", "expert_id", True, size=36),
            Attr("enum", "status", True, default="pending", enum=["pending", "accepted", "declined"]),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_top5_req_id", "unique", ["request_id"]),
        ],
    ),
    Collection(
        id="top5_events",
        name="top5_events",
        attributes=[
            Attr("integer", "event_id", True),
            Attr("integer", "application_id", True),
            Attr("string", "actor_id", False, size=36),
            Attr("string", "event_type", True, size=64),
            Attr("string", "payload", False, size=10000),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_top5_event_id", "unique", ["event_id"]),
            Index("idx_top5_event_app", "key", ["application_id"]),
        ],
    ),
    Collection(
        id="achievement_temporary_ratings",
        name="achievement_temporary_ratings",
        attributes=[
            Attr("integer", "achievement_id", True),
            Attr("integer", "application_id", True),
            Attr("integer", "display_rank", True),
            Attr("float", "temporary_strength", True),
            Attr("datetime", "created_at", False),
            Attr("datetime", "updated_at", False),
        ],
        indexes=[
            Index("uq_temp_rating_ach", "unique", ["achievement_id"]),
        ],
    ),
    Collection(
        id="submission_fingerprints",
        name="submission_fingerprints",
        attributes=[
            Attr("integer", "fingerprint_id", True),
            Attr("enum", "submission_type", True, enum=["achievement", "completion", "top5", "report"]),
            Attr("string", "submitter_id", True, size=36),
            Attr("string", "fingerprint", True, size=128),
            Attr("integer", "submission_id", False),
            Attr("datetime", "created_at", False),
        ],
        indexes=[
            Index("uq_fingerprint_id", "unique", ["fingerprint_id"]),
            Index("uq_submission_fingerprint", "unique", ["submission_type", "submitter_id", "fingerprint"]),
            Index("idx_fingerprint_submission", "key", ["submission_type", "submission_id"]),
        ],
    ),
]


def _wait_attr(databases, db_id: str, coll_id: str, key: str, timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            attr = databases.get_attribute(db_id, coll_id, key)
            status = attr.get("status") if isinstance(attr, dict) else getattr(attr, "status", "available")
            if status == "available":
                return
            if status == "failed":
                raise RuntimeError(f"Attribute {coll_id}.{key} failed: {attr}")
        except AppwriteException as exc:
            if exc.code != 404:
                raise
        time.sleep(1)
    raise TimeoutError(f"Attribute {coll_id}.{key} not available after {timeout}s")


def ensure_database(databases, db_id: str, name: str, dry_run: bool) -> None:
    try:
        databases.get(db_id)
        print(f"[ok] database {db_id}")
        return
    except AppwriteException as exc:
        if exc.code != 404:
            raise
    if dry_run:
        print(f"[dry-run] create database {db_id}")
        return
    databases.create(db_id, name)
    print(f"[created] database {db_id}")


def ensure_collection(databases, db_id: str, coll: Collection, dry_run: bool) -> None:
    try:
        databases.get_collection(db_id, coll.id)
        print(f"[ok] collection {coll.id}")
    except AppwriteException as exc:
        if exc.code != 404:
            raise
        if dry_run:
            print(f"[dry-run] create collection {coll.id}")
        else:
            databases.create_collection(db_id, coll.id, coll.name, permissions=coll.permissions or SERVER_PERMS, document_security=False)
            print(f"[created] collection {coll.id}")


def ensure_attribute(databases, db_id: str, coll_id: str, attr: Attr, dry_run: bool) -> None:
    try:
        databases.get_attribute(db_id, coll_id, attr.key)
        print(f"  [ok] attr {coll_id}.{attr.key}")
        return
    except AppwriteException as exc:
        if exc.code != 404:
            raise
    if dry_run:
        print(f"  [dry-run] attr {coll_id}.{attr.key} ({attr.kind})")
        return

    kwargs = dict(database_id=db_id, collection_id=coll_id, key=attr.key, required=attr.required)
    if attr.kind == "string":
        databases.create_string_attribute(**kwargs, size=attr.size, default=attr.default, array=attr.array)
    elif attr.kind == "integer":
        databases.create_integer_attribute(**kwargs, min=attr.min, max=attr.max, default=attr.default, array=attr.array)
    elif attr.kind == "float":
        databases.create_float_attribute(**kwargs, min=attr.min, max=attr.max, default=attr.default, array=attr.array)
    elif attr.kind == "boolean":
        databases.create_boolean_attribute(**kwargs, default=attr.default, array=attr.array)
    elif attr.kind == "datetime":
        databases.create_datetime_attribute(**kwargs, default=attr.default, array=attr.array)
    elif attr.kind == "enum":
        databases.create_enum_attribute(**kwargs, elements=attr.enum, default=attr.default, array=attr.array)
    else:
        raise ValueError(f"Unsupported attribute kind: {attr.kind}")
    print(f"  [created] attr {coll_id}.{attr.key}")
    _wait_attr(databases, db_id, coll_id, attr.key)


def ensure_index(databases, db_id: str, coll_id: str, index: Index, dry_run: bool) -> None:
    try:
        databases.get_index(db_id, coll_id, index.key)
        print(f"  [ok] index {coll_id}.{index.key}")
        return
    except AppwriteException as exc:
        if exc.code != 404:
            raise
    if dry_run:
        print(f"  [dry-run] index {coll_id}.{index.key}")
        return
    databases.create_index(db_id, coll_id, index.key, index.type, index.attributes, orders=index.orders)
    print(f"  [created] index {coll_id}.{index.key}")


def provision(*, dry_run: bool = False) -> None:
    settings = get_settings()
    db_id = settings.appwrite_database_id
    databases = get_databases()
    ensure_database(databases, db_id, "GAL", dry_run=dry_run)
    for coll in COLLECTIONS:
        ensure_collection(databases, db_id, coll, dry_run=dry_run)
        for attr in coll.attributes:
            ensure_attribute(databases, db_id, coll.id, attr, dry_run=dry_run)
        for index in coll.indexes:
            ensure_index(databases, db_id, coll.id, index, dry_run=dry_run)
    print("Provisioning complete.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Provision Appwrite schema for GAL")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without calling Appwrite")
    args = parser.parse_args()
    try:
        provision(dry_run=args.dry_run)
    except AppwriteException as exc:
        print(f"Appwrite error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
