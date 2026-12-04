"""Проверки адаптера legacy ``Databases`` -> ``TablesDB``."""

from __future__ import annotations

from typing import Any

from app.appwrite.tables_adapter import TablesDBDatabasesAdapter


class FakeTablesDB:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _record(self, name: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((name, args, kwargs))
        return {"ok": True}

    def get(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("get", *args, **kwargs)

    def create(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("create", *args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("delete", *args, **kwargs)

    def get_table(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("get_table", *args, **kwargs)

    def create_table(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("create_table", *args, **kwargs)

    def update_table(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("update_table", *args, **kwargs)

    def delete_table(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("delete_table", *args, **kwargs)

    def list_tables(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("list_tables", *args, **kwargs)

    def get_column(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("get_column", *args, **kwargs)

    def list_columns(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("list_columns", *args, **kwargs)

    def delete_column(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("delete_column", *args, **kwargs)

    def create_string_column(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("create_string_column", *args, **kwargs)

    def update_string_column(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("update_string_column", *args, **kwargs)

    def get_index(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("get_index", *args, **kwargs)

    def create_index(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("create_index", *args, **kwargs)

    def create_row(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("create_row", *args, **kwargs)

    def get_row(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("get_row", *args, **kwargs)

    def list_rows(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        result = self._record("list_rows", *args, **kwargs)
        result["rows"] = [{"$id": "r1"}]
        return result

    def update_row(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("update_row", *args, **kwargs)

    def delete_row(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("delete_row", *args, **kwargs)

    def delete_rows(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("delete_rows", *args, **kwargs)

    def upsert_row(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._record("upsert_row", *args, **kwargs)


def test_collection_maps_to_table_with_row_security() -> None:
    tables = FakeTablesDB()
    db = TablesDBDatabasesAdapter(tables)

    db.create_collection("gal", "profiles", "Profiles", document_security=False)

    name, args, kwargs = tables.calls[-1]
    assert name == "create_table"
    assert args == ("gal", "profiles", "Profiles")
    assert kwargs["row_security"] is False


def test_attribute_maps_to_column() -> None:
    tables = FakeTablesDB()
    db = TablesDBDatabasesAdapter(tables)

    db.create_string_attribute(
        database_id="gal", collection_id="profiles", key="id", size=36, required=True
    )

    name, args, kwargs = tables.calls[-1]
    assert name == "create_string_column"
    assert args == ("gal", "profiles", "id")
    assert kwargs == {"size": 36, "required": True}


def test_attribute_update_maps_to_column_update() -> None:
    tables = FakeTablesDB()
    db = TablesDBDatabasesAdapter(tables)

    db.update_string_attribute(
        database_id="gal",
        collection_id="top5_applications",
        key="evidence_url",
        required=False,
        default=None,
        size=2000,
    )

    name, args, kwargs = tables.calls[-1]
    assert name == "update_string_column"
    assert args == ("gal", "top5_applications", "evidence_url")
    assert kwargs == {"required": False, "default": None, "size": 2000}


def test_index_attributes_map_to_columns() -> None:
    tables = FakeTablesDB()
    db = TablesDBDatabasesAdapter(tables)

    db.create_index("gal", "profiles", "pk", "unique", ["id"], orders=["ASC"])

    name, args, kwargs = tables.calls[-1]
    assert name == "create_index"
    assert args == ("gal", "profiles", "pk", "unique")
    assert kwargs == {"columns": ["id"], "orders": ["ASC"]}


def test_documents_map_to_rows_and_back() -> None:
    tables = FakeTablesDB()
    db = TablesDBDatabasesAdapter(tables)

    db.create_document("gal", "profiles", "p1", {"id": "p1"})
    assert tables.calls[-1][0] == "create_row"

    result = db.list_documents("gal", "profiles")
    assert "documents" in result
    assert result["documents"] == [{"$id": "r1"}]
