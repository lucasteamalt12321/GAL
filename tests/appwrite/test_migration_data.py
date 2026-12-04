"""Локальные проверки переноса данных: Supabase и Appwrite подменены фейками."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from appwrite.exception import AppwriteException

from scripts.appwrite_migrate_data import (
    SCHEMA,
    TABLE_MAP,
    _doc_id,
    _file_id,
    _normalize_value,
    migrate_data,
    migrate_users,
    seed_id_counters,
)


class FakeSupabaseTable:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.start = 0
        self.end = 0

    def select(self, *_args: Any, **_kwargs: Any) -> FakeSupabaseTable:
        return self

    def range(self, start: int, end: int) -> FakeSupabaseTable:
        self.start, self.end = start, end
        return self

    def execute(self) -> SimpleNamespace:
        return SimpleNamespace(data=self.rows[self.start : self.end + 1])


class FakeSupabaseBucket:
    def __init__(
        self, files: dict[str, bytes], listing: dict[str, list[dict[str, Any]]]
    ) -> None:
        self.files = files
        self.listing = listing
        self.downloads: list[str] = []

    def download(self, path: str) -> bytes:
        self.downloads.append(path)
        return self.files[path]

    def list(self, prefix: str = "") -> dict[str, list[dict[str, Any]]]:
        return {"data": self.listing.get(prefix, [])}


class FakeSupabase:
    def __init__(
        self,
        rows: dict[str, list[dict[str, Any]]],
        files: dict[str, bytes],
        listing: dict[str, list[dict[str, Any]]],
    ) -> None:
        self.rows = rows
        self.bucket = FakeSupabaseBucket(files, listing)
        self.storage = SimpleNamespace(from_=lambda _bucket: self.bucket)

    def table(self, name: str) -> FakeSupabaseTable:
        return FakeSupabaseTable(self.rows.get(name, []))


class FakeDatabases:
    def __init__(self) -> None:
        self.documents: dict[str, dict[str, dict[str, Any]]] = {}
        self.create_calls: list[tuple[str, str, dict[str, Any]]] = []

    def get_document(self, db_id: str, collection: str, doc_id: str) -> dict[str, Any]:
        item = self.documents.get(collection, {}).get(doc_id)
        if item is None:
            raise AppwriteException("missing", code=404)
        return item

    def create_document(
        self,
        db_id: str,
        collection: str,
        doc_id: str,
        *,
        data: dict[str, Any],
        **_kwargs: Any,
    ) -> dict[str, Any]:
        self.create_calls.append((collection, doc_id, data))
        stored = self.documents.setdefault(collection, {})
        if doc_id in stored:
            raise AppwriteException("conflict", code=409)
        stored[doc_id] = dict(data)
        return stored[doc_id]

    def update_document(
        self,
        db_id: str,
        collection: str,
        doc_id: str,
        *,
        data: dict[str, Any] | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        self.documents.setdefault(collection, {})[doc_id] = dict(data or {})
        return self.documents[collection][doc_id]

    def list_documents(
        self,
        db_id: str,
        collection: str,
        *,
        queries: Any = None,
        total: bool | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        documents = list(self.documents.get(collection, {}).values())
        return {"total": len(documents), "documents": documents}


class FakeStorage:
    def __init__(self, conflict_once: set[str] | None = None) -> None:
        self.files: dict[str, bytes] = {}
        self.conflict_once = conflict_once or set()
        self.create_calls: list[tuple[str, str]] = []

    def create_file(
        self, bucket_id: str, file_id: str, file: Any, **_kwargs: Any
    ) -> dict[str, Any]:
        self.create_calls.append((bucket_id, file_id))
        if file_id in self.conflict_once:
            self.conflict_once.remove(file_id)
            raise AppwriteException("conflict", code=409)
        self.files[file_id] = bytes(file.data)
        return {"$id": file_id}

    def delete_file(self, bucket_id: str, file_id: str) -> None:
        self.files.pop(file_id, None)

    def get_file_download(self, bucket_id: str, file_id: str) -> bytes:
        return self.files[file_id]


def _fixture() -> tuple[FakeSupabase, FakeDatabases, FakeStorage]:
    expires = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    rows: dict[str, list[dict[str, Any]]] = {
        "profiles": [
            {
                "id": "11111111-1111-4111-8111-111111111111",
                "username": "lucasteam",
                "display_name": "Lucas",
                "avatar_url": None,
                "role": "admin",
                "created_at": expires,
                "legacy_user_id": "must-be-filtered",
            }
        ],
        "achievements": [
            {
                "id": 71,
                "title": "Я тоже писатель!",
                "description": "описание",
                "requirements": "требования",
                "category_id": 1,
                "creator_id": "11111111-1111-4111-8111-111111111111",
                "status": "published",
                "ranking_status": "ranked",
                "average_position": Decimal("2.50"),
                "rank": 4,
                "rank_order": Decimal("0.125"),
                "evaluation_count": 3,
                "bt_strength": 0.75,
                "bt_rating": 1200.5,
                "bt_comparisons": 12,
                "bt_updated_at": expires,
                "bt_rating_se": 21.5,
                "bt_rating_ci_low": 1158.0,
                "bt_rating_ci_high": 1243.0,
                "created_at": expires,
                "updated_at": expires,
                "old_achievement_id": 999,
            }
        ],
        "oauth_codes": [
            {
                "code_hash": "a" * 64,
                "client_id": "lthub",
                "profile_id": "11111111-1111-4111-8111-111111111111",
                "redirect_uri": "https://gal.ravva.su/auth/callback",
                "code_challenge": "c" * 43,
                "expires_at": expires,
                "used_at": None,
                "scope": "openid",
            }
        ],
        "oauth_tokens": [
            {
                "token_hash": "b" * 64,
                "client_id": "lthub",
                "profile_id": "11111111-1111-4111-8111-111111111111",
                "created_at": "2026-01-02T03:04:05Z",
                "expires_at": 1767323045,
                "revoked_at": expires,
                "unused_column": "ignored",
            }
        ],
        "top5_applications": [
            {
                "id": 12,
                "achievement_id": 71,
                "applicant_id": "11111111-1111-4111-8111-111111111111",
                "proposed_position": 2,
                "justification": "обоснование",
                "evidence_url": "https://example.org/proof",
                "evidence_note": "",
                "status": "expert_review",
                "decided_by": None,
                "decided_at": None,
                "decision_reason": "",
                "converted_at": None,
                "created_at": expires,
                "updated_at": expires,
                "completion_id": 8,
                "requested_place": 99,
            }
        ],
        "proofs": [
            {
                "id": 5,
                "completion_id": 8,
                "storage_path": "user/one.png",
                "proof_type": "image",
                "description": "",
                "created_at": expires,
                "content_hash": "0" * 64,
            },
            {
                "id": 6,
                "completion_id": 8,
                "storage_path": "2026/two.png",
                "proof_type": "image",
                "description": "",
                "created_at": expires,
                "content_hash": "1" * 64,
            },
        ],
    }
    files = {
        "user/one.png": b"one",
        "2026/two.png": b"two",
        "root.txt": b"root",
    }
    listing = {
        "": [
            {"name": "2026", "id": None, "type": "folder"},
            {"name": "root.txt", "id": "root-id"},
        ],
        "2026": [{"name": "two.png", "id": "two-id"}],
    }
    return FakeSupabase(rows, files, listing), FakeDatabases(), FakeStorage()


def test_migrate_data_copies_all_tables_filters_unknown_columns_and_normalizes() -> (
    None
):
    supabase, databases, storage = _fixture()
    result = migrate_data(
        supabase=supabase,
        databases=databases,
        storage=storage,
        db_id="gal",
        bucket_id="proofs",
    )

    assert result["ok"] is True
    assert result["errors"] == 0
    for table, collection, _pk, _attr in TABLE_MAP:
        assert len(databases.documents.get(collection, {})) == len(
            supabase.rows.get(table, [])
        )

    for collection, doc_id, data in databases.create_calls:
        allowed = set(SCHEMA[collection])
        assert set(data) <= allowed

    profile = databases.documents["profiles"]["11111111-1111-4111-8111-111111111111"]
    assert "legacy_user_id" not in profile
    assert (
        profile["created_at"] == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC).isoformat()
    )

    achievement = databases.documents["achievements"]["71"]
    assert "old_achievement_id" not in achievement
    assert achievement["average_position"] == 2.5
    assert achievement["rank_order"] == 0.125
    for key in (
        "bt_rating_se",
        "bt_rating_ci_low",
        "bt_rating_ci_high",
        "rank_order",
        "updated_at",
    ):
        assert key in achievement

    application = databases.documents["top5_applications"]["12"]
    assert application["status"] == "expert_review"
    assert application["completion_id"] == 8
    assert "requested_place" not in application


def test_seed_id_counters_starts_after_max_existing_id() -> None:
    supabase, databases, storage = _fixture()
    migrate_data(
        supabase=supabase,
        databases=databases,
        storage=storage,
        db_id="gal",
        bucket_id="proofs",
    )

    counters = databases.documents["id_counters"]
    assert counters["achievements"]["next_value"] == 72
    assert counters["proofs"]["next_value"] == 7
    assert counters["top5_applications"]["next_value"] == 13


def test_seed_id_counters_never_lowers_existing_value() -> None:
    _supabase, databases, _storage = _fixture()
    databases.documents["achievements"] = {
        "71": {"$id": "71", "id": 71},
    }
    databases.documents["id_counters"] = {
        "achievements": {"$id": "achievements", "next_value": 500},
    }

    seeded = seed_id_counters(databases, "gal", {"achievements"})

    assert seeded == {"achievements": 500}
    assert databases.documents["id_counters"]["achievements"]["next_value"] == 500


def test_oauth_primary_keys_and_epoch_columns() -> None:
    supabase, databases, storage = _fixture()
    migrate_data(
        supabase=supabase,
        databases=databases,
        storage=storage,
        db_id="gal",
        bucket_id="proofs",
    )

    code = databases.documents["oauth_codes"][_doc_id("a" * 64, "oauth_codes")]
    assert code["code_hash"] == "a" * 64
    assert code["expires_at"] == int(
        datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC).timestamp()
    )
    assert code["used_at"] is None
    assert "scope" not in code

    token = databases.documents["oauth_tokens"][_doc_id("b" * 64, "oauth_tokens")]
    assert token["token_hash"] == "b" * 64
    assert token["created_at"] == 1767323045
    assert isinstance(token["expires_at"], int)
    assert isinstance(token["revoked_at"], int)
    assert "unused_column" not in token


def test_storage_files_get_deterministic_ids_and_verified_hashes() -> None:
    supabase, databases, storage = _fixture()
    result = migrate_data(
        supabase=supabase,
        databases=databases,
        storage=storage,
        db_id="gal",
        bucket_id="proofs",
    )

    assert sorted(supabase.bucket.downloads) == [
        "2026/two.png",
        "root.txt",
        "user/one.png",
    ]
    assert result["files"] == 3
    assert result["files_verified"] == 3
    assert set(storage.create_calls) == {
        ("proofs", _file_id("user/one.png")),
        ("proofs", _file_id("2026/two.png")),
        ("proofs", _file_id("root.txt")),
    }
    for path, content in supabase.bucket.files.items():
        assert storage.files[_file_id(path)] == content
        assert (
            _file_id(path) == "f_" + hashlib.sha1(path.encode()).hexdigest()[:35][:34]
        )


def test_dry_run_does_not_write_documents_or_files() -> None:
    supabase, databases, storage = _fixture()

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("dry-run must not write")

    databases.create_document = fail  # type: ignore[method-assign]
    databases.update_document = fail  # type: ignore[method-assign]
    storage.create_file = fail  # type: ignore[method-assign]

    result = migrate_data(
        supabase=supabase,
        databases=databases,
        storage=storage,
        db_id="gal",
        bucket_id="proofs",
        dry_run=True,
    )

    assert result["errors"] == 0
    assert result["created"] == 0
    assert result["files"] == 0
    assert result["dry-run"] > 0
    assert databases.documents == {}
    assert storage.files == {}


def test_normalize_value_covers_datetime_json_decimal_and_uuid() -> None:
    moment = datetime(2026, 1, 2, 3, 4, 5)
    uid = UUID("11111111-1111-4111-8111-111111111111")
    assert _normalize_value(moment) == moment.isoformat()
    assert (
        _normalize_value({"a": [1, uid]})
        == '{"a": [1, "11111111-1111-4111-8111-111111111111"]}'
    )
    assert _normalize_value([1, 2]) == "[1, 2]"
    assert _normalize_value(Decimal("2.50")) == 2.5
    assert _normalize_value(Decimal(3)) == 3
    assert _normalize_value(uid) == str(uid)


class FakeSupabaseAuthAdmin:
    def __init__(self, users: list[Any]) -> None:
        self.users = users

    def list_users(self, page: int = 1, per_page: int = 1000) -> list[Any]:
        start = (page - 1) * per_page
        return self.users[start : start + per_page]


class FakeSupabaseWithAuth:
    def __init__(self, users: list[Any]) -> None:
        self.auth = SimpleNamespace(admin=FakeSupabaseAuthAdmin(users))


class FakeAppwriteUsers:
    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.prefs: dict[str, dict[str, Any]] = {}
        self.verified: set[str] = set()

    def get(self, uid: str) -> dict[str, Any]:
        item = self.users.get(uid)
        if item is None:
            raise AppwriteException("missing", code=404)
        return item

    def create(
        self,
        uid: str,
        *,
        email: str,
        password: str,
        name: str,
    ) -> dict[str, Any]:
        if uid in self.users:
            raise AppwriteException("conflict", code=409)
        self.users[uid] = {
            "$id": uid,
            "email": email,
            "password": password,
            "name": name,
        }
        return self.users[uid]

    def update_email_verification(self, uid: str, value: bool) -> None:
        if value:
            self.verified.add(uid)

    def update_prefs(self, uid: str, *, prefs: dict[str, Any]) -> None:
        self.prefs[uid] = dict(prefs)


def _auth_user(
    uid: str,
    email: str,
    *,
    username: str = "u",
    display_name: str | None = None,
) -> SimpleNamespace:
    metadata = {"username": username}
    if display_name:
        metadata["display_name"] = display_name
    return SimpleNamespace(id=uid, email=email, user_metadata=metadata)


def test_migrate_users_preserves_ids_and_sets_initial_password() -> None:
    source = FakeSupabaseWithAuth(
        [
            _auth_user("11111111-1111-4111-8111-111111111111", "a@example.com"),
            _auth_user(
                "22222222-2222-4222-8222-222222222222",
                "b@example.com",
                display_name="Bee",
            ),
        ]
    )
    target = FakeAppwriteUsers()

    result = migrate_users(source, target, "12345678", dry_run=False)

    assert result == {"created": 2, "skipped": 0, "errors": 0, "dry-run": 0}
    assert set(target.users) == {
        "11111111-1111-4111-8111-111111111111",
        "22222222-2222-4222-8222-222222222222",
    }
    assert (
        target.users["11111111-1111-4111-8111-111111111111"]["password"] == "12345678"
    )
    assert target.users["22222222-2222-4222-8222-222222222222"]["name"] == "Bee"
    assert target.prefs["22222222-2222-4222-8222-222222222222"]["username"] == "u"
    assert target.verified == set(target.users)


def test_migrate_users_skips_existing_and_never_resets_password() -> None:
    uid = "11111111-1111-4111-8111-111111111111"
    source = FakeSupabaseWithAuth([_auth_user(uid, "a@example.com")])
    target = FakeAppwriteUsers()
    target.users[uid] = {"$id": uid, "password": "already-changed"}

    result = migrate_users(source, target, "12345678", dry_run=False)

    assert result["skipped"] == 1
    assert result["created"] == 0
    assert target.users[uid]["password"] == "already-changed"


def test_migrate_users_dry_run_writes_nothing() -> None:
    source = FakeSupabaseWithAuth(
        [_auth_user("11111111-1111-4111-8111-111111111111", "a@example.com")]
    )
    target = FakeAppwriteUsers()

    result = migrate_users(source, target, "12345678", dry_run=True)

    assert result["dry-run"] == 1
    assert result["created"] == 0
    assert target.users == {}
