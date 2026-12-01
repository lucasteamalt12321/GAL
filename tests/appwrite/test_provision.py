"""Локальные проверки provision: фейковый SDK без сети."""

from __future__ import annotations

from typing import Any

import pytest
from appwrite.exception import AppwriteException

from scripts.appwrite_migrate_data import SCHEMA, TABLE_MAP
from scripts.appwrite_provision import (
    BUCKET_ID,
    COLLECTIONS,
    COUNTER_COLLECTION,
    provision,
)


def _missing() -> AppwriteException:
    return AppwriteException("missing", code=404)


class FakeDatabases:
    def __init__(self) -> None:
        self.databases: dict[str, dict[str, Any]] = {}
        self.collections: dict[str, dict[str, Any]] = {}
        self.attributes: dict[tuple[str, str], dict[str, Any]] = {}
        self.indexes: dict[tuple[str, str], dict[str, Any]] = {}
        self.created: list[str] = []

    def get(self, database_id: str) -> dict[str, Any]:
        if database_id not in self.databases:
            raise _missing()
        return self.databases[database_id]

    def create(self, database_id: str, name: str) -> None:
        self.created.append(f"database:{database_id}")
        if database_id in self.databases:
            raise AppwriteException("conflict", code=409)
        self.databases[database_id] = {"name": name}

    def get_collection(self, database_id: str, collection_id: str) -> dict[str, Any]:
        if collection_id not in self.collections:
            raise _missing()
        return self.collections[collection_id]

    def create_collection(
        self,
        database_id: str,
        collection_id: str,
        name: str,
        *,
        permissions: list[str] | None = None,
        document_security: bool | None = None,
    ) -> None:
        self.created.append(f"collection:{collection_id}")
        if collection_id in self.collections:
            raise AppwriteException("conflict", code=409)
        self.collections[collection_id] = {
            "permissions": list(permissions or []),
            "document_security": document_security,
            "name": name,
        }

    def get_attribute(
        self, database_id: str, collection_id: str, key: str
    ) -> dict[str, Any]:
        item = self.attributes.get((collection_id, key))
        if item is None:
            raise _missing()
        return item

    def create_string_attribute(
        self, *, database_id: str, collection_id: str, key: str, **kwargs: Any
    ) -> None:
        self._create_attr(collection_id, key, "string", kwargs)

    def create_integer_attribute(
        self, *, database_id: str, collection_id: str, key: str, **kwargs: Any
    ) -> None:
        self._create_attr(collection_id, key, "integer", kwargs)

    def create_float_attribute(
        self, *, database_id: str, collection_id: str, key: str, **kwargs: Any
    ) -> None:
        self._create_attr(collection_id, key, "float", kwargs)

    def create_boolean_attribute(
        self, *, database_id: str, collection_id: str, key: str, **kwargs: Any
    ) -> None:
        self._create_attr(collection_id, key, "boolean", kwargs)

    def create_enum_attribute(
        self, *, database_id: str, collection_id: str, key: str, **kwargs: Any
    ) -> None:
        self._create_attr(collection_id, key, "enum", kwargs)

    def create_datetime_attribute(
        self, *, database_id: str, collection_id: str, key: str, **kwargs: Any
    ) -> None:
        self._create_attr(collection_id, key, "datetime", kwargs)

    def _create_attr(
        self, collection_id: str, key: str, kind: str, kwargs: dict[str, Any]
    ) -> None:
        self.created.append(f"attr:{collection_id}.{key}")
        self.attributes[(collection_id, key)] = {
            "status": "available",
            "kind": kind,
            **kwargs,
        }

    def get_index(
        self, database_id: str, collection_id: str, key: str
    ) -> dict[str, Any]:
        item = self.indexes.get((collection_id, key))
        if item is None:
            raise _missing()
        return item

    def create_index(
        self,
        database_id: str,
        collection_id: str,
        key: str,
        index_type: str,
        attributes: list[str],
        **kwargs: Any,
    ) -> None:
        self.created.append(f"index:{collection_id}.{key}")
        self.indexes[(collection_id, key)] = {
            "type": index_type,
            "attributes": attributes,
            **kwargs,
        }


class FakeStorage:
    def __init__(self) -> None:
        self.buckets: dict[str, dict[str, Any]] = {}
        self.created: list[str] = []

    def get_bucket(self, bucket_id: str) -> dict[str, Any]:
        if bucket_id not in self.buckets:
            raise _missing()
        return self.buckets[bucket_id]

    def create_bucket(
        self,
        bucket_id: str,
        name: str,
        *,
        permissions: list[str] | None = None,
        file_security: bool | None = None,
    ) -> None:
        self.created.append(bucket_id)
        self.buckets[bucket_id] = {
            "name": name,
            "permissions": list(permissions or []),
            "file_security": file_security,
        }


def _conflict() -> AppwriteException:
    return AppwriteException("conflict", code=409)


class _ConflictDatabases(FakeDatabases):
    """GET says 404 while CREATE races and answers 409."""

    def get(self, database_id: str) -> dict[str, Any]:
        raise _missing()

    def get_collection(self, database_id: str, collection_id: str) -> dict[str, Any]:
        raise _missing()

    def get_attribute(
        self, database_id: str, collection_id: str, key: str
    ) -> dict[str, Any]:
        raise _missing()

    def get_index(
        self, database_id: str, collection_id: str, key: str
    ) -> dict[str, Any]:
        raise _missing()

    def create(self, *_args: Any, **_kwargs: Any) -> None:
        raise _conflict()

    def create_collection(self, *_args: Any, **_kwargs: Any) -> None:
        raise _conflict()

    def create_string_attribute(self, *_args: Any, **_kwargs: Any) -> None:
        raise _conflict()

    def create_integer_attribute(self, *_args: Any, **_kwargs: Any) -> None:
        raise _conflict()

    def create_float_attribute(self, *_args: Any, **_kwargs: Any) -> None:
        raise _conflict()

    def create_boolean_attribute(self, *_args: Any, **_kwargs: Any) -> None:
        raise _conflict()

    def create_enum_attribute(self, *_args: Any, **_kwargs: Any) -> None:
        raise _conflict()

    def create_datetime_attribute(self, *_args: Any, **_kwargs: Any) -> None:
        raise _conflict()

    def create_index(self, *_args: Any, **_kwargs: Any) -> None:
        raise _conflict()


class _ConflictStorage(FakeStorage):
    def get_bucket(self, bucket_id: str) -> dict[str, Any]:
        raise _missing()

    def create_bucket(self, *_args: Any, **_kwargs: Any) -> None:
        raise _conflict()


def test_provision_creates_private_bucket_counter_and_all_collections() -> None:
    databases, storage = FakeDatabases(), FakeStorage()
    provision(databases=databases, storage=storage, db_id="gal", bucket_id=BUCKET_ID)

    assert "gal" in databases.databases
    assert storage.buckets[BUCKET_ID]["permissions"] == []
    assert storage.buckets[BUCKET_ID]["file_security"] is False
    assert COUNTER_COLLECTION in databases.collections
    counter_attrs = {
        key for coll, key in databases.attributes if coll == COUNTER_COLLECTION
    }
    assert counter_attrs == {"next_value"}
    assert {coll for coll, _ in databases.attributes} == {
        coll.id for coll in COLLECTIONS
    }

    for collection in COLLECTIONS:
        saved = databases.collections[collection.id]
        assert saved["permissions"] == []
        assert saved["document_security"] is False


def test_provision_schema_matches_migration_column_map() -> None:
    by_id = {coll.id: {attr.key for attr in coll.attributes} for coll in COLLECTIONS}
    assert set(by_id) == {
        collection for _table, collection, _pk, _attr in TABLE_MAP
    } | {COUNTER_COLLECTION}
    for collection, kinds in SCHEMA.items():
        assert by_id[collection] == set(kinds)

    attrs = {
        coll.id: {attr.key: attr for attr in coll.attributes} for coll in COLLECTIONS
    }
    assert attrs["oauth_codes"]["expires_at"].kind == "integer"
    assert attrs["oauth_codes"]["used_at"].kind == "integer"
    assert attrs["oauth_tokens"]["created_at"].kind == "integer"
    assert attrs["oauth_tokens"]["expires_at"].kind == "integer"
    assert attrs["oauth_tokens"]["revoked_at"].kind == "integer"
    top5_status = attrs["top5_applications"]["status"]
    assert top5_status.enum == [
        "pending",
        "expert_review",
        "approved",
        "rejected",
        "converted",
        "cancelled",
    ]
    assert attrs["top5_events"]["payload"].kind == "string"
    assert attrs["submission_fingerprints"]["canonical_payload"].kind == "string"


def test_provision_tolerates_409_and_is_idempotent() -> None:
    databases, storage = FakeDatabases(), FakeStorage()
    provision(databases=databases, storage=storage, db_id="gal", bucket_id=BUCKET_ID)
    first_created = list(databases.created)
    provision(databases=databases, storage=storage, db_id="gal", bucket_id=BUCKET_ID)
    assert databases.created == first_created
    assert storage.created == [BUCKET_ID]

    conflict_db, conflict_storage = _ConflictDatabases(), _ConflictStorage()
    provision(
        databases=conflict_db,
        storage=conflict_storage,
        db_id="gal",
        bucket_id=BUCKET_ID,
    )
    assert conflict_db.created == []
    assert conflict_storage.created == []


def test_dry_run_never_creates_objects() -> None:
    databases, storage = FakeDatabases(), FakeStorage()
    provision(
        dry_run=True,
        databases=databases,
        storage=storage,
        db_id="gal",
        bucket_id=BUCKET_ID,
    )
    assert databases.created == []
    assert storage.created == []
    assert databases.databases == {}
    assert databases.collections == {}


@pytest.mark.parametrize("kind", ["datetime"])
def test_timestamp_defaults_are_not_set(kind: str) -> None:
    attrs = [
        attr for coll in COLLECTIONS for attr in coll.attributes if attr.kind == kind
    ]
    assert attrs
    assert all(attr.default is None for attr in attrs)
