"""TableDB adapter: old ``Databases`` interface over the new ``TablesDB`` API.

Appwrite 2.7 exposes both the legacy collections/documents API and the new
tables/rows API. The generated project API key grants ``tables.*`` /
``rows.*`` / ``columns.*`` scopes, so runtime and migration must use
``TablesDB``. The rest of the codebase still speaks the legacy
``Databases`` method names (``create_collection``, ``create_document``,
``create_string_attribute`` ...), therefore this adapter translates the
legacy surface to the new one instead of rewriting every call site.

It deliberately mirrors the subset of the SDK used by GAL:

* databases/collections -> tables
* attributes -> columns
* documents -> rows
* indexes keep their names but take ``columns=`` instead of ``attributes=``

Payloads keep the legacy key names (``documents``/``total``) so existing
callers and tests do not need to branch on the backend.
"""

from __future__ import annotations

from typing import Any

from appwrite.services.tables_db import TablesDB


class TablesDBDatabasesAdapter:
    """Translate the legacy ``Databases`` service calls to ``TablesDB``."""

    def __init__(self, tables: TablesDB) -> None:
        self._tables = tables

    # --------------------------------------------------------------- database
    def get(self, database_id: str) -> dict[str, Any]:
        return self._tables.get(database_id)

    def create(self, database_id: str, name: str) -> dict[str, Any]:
        return self._tables.create(database_id, name)

    def delete(self, database_id: str) -> dict[str, Any]:
        return self._tables.delete(database_id)

    # ---------------------------------------------------------------- tables
    def get_collection(self, database_id: str, collection_id: str) -> dict[str, Any]:
        return self._tables.get_table(database_id, collection_id)

    def create_collection(
        self,
        database_id: str,
        collection_id: str,
        name: str,
        *,
        permissions: list[str] | None = None,
        document_security: bool | None = None,
    ) -> dict[str, Any]:
        return self._tables.create_table(
            database_id,
            collection_id,
            name,
            permissions=permissions,
            row_security=document_security,
        )

    def update_collection(
        self,
        database_id: str,
        collection_id: str,
        name: str,
        *,
        permissions: list[str] | None = None,
        document_security: bool | None = None,
    ) -> dict[str, Any]:
        return self._tables.update_table(
            database_id,
            collection_id,
            name,
            permissions=permissions,
            row_security=document_security,
        )

    def delete_collection(self, database_id: str, collection_id: str) -> None:
        self._tables.delete_table(database_id, collection_id)

    def list_collections(self, database_id: str, **kwargs: Any) -> dict[str, Any]:
        return self._tables.list_tables(database_id, **kwargs)

    # --------------------------------------------------------------- columns
    def get_attribute(
        self, database_id: str, collection_id: str, key: str
    ) -> dict[str, Any]:
        return self._tables.get_column(database_id, collection_id, key)

    def list_attributes(
        self, database_id: str, collection_id: str, **kwargs: Any
    ) -> dict[str, Any]:
        return self._tables.list_columns(database_id, collection_id, **kwargs)

    def delete_attribute(self, database_id: str, collection_id: str, key: str) -> None:
        self._tables.delete_column(database_id, collection_id, key)

    def _column(self, kind: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        database_id = kwargs.pop("database_id")
        collection_id = kwargs.pop("collection_id")
        key = kwargs.pop("key")
        method = getattr(self._tables, f"create_{kind}_column")
        return method(database_id, collection_id, key, **kwargs)

    def create_string_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._column("string", **kwargs)

    def create_integer_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._column("integer", **kwargs)

    def create_float_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._column("float", **kwargs)

    def create_boolean_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._column("boolean", **kwargs)

    def create_enum_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._column("enum", **kwargs)

    def create_datetime_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._column("datetime", **kwargs)

    def _update_column(self, kind: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        database_id = kwargs.pop("database_id")
        collection_id = kwargs.pop("collection_id")
        key = kwargs.pop("key")
        method = getattr(self._tables, f"update_{kind}_column")
        return method(database_id, collection_id, key, **kwargs)

    def update_string_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._update_column("string", **kwargs)

    def update_integer_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._update_column("integer", **kwargs)

    def update_float_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._update_column("float", **kwargs)

    def update_boolean_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._update_column("boolean", **kwargs)

    def update_enum_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._update_column("enum", **kwargs)

    def update_datetime_attribute(self, **kwargs: Any) -> dict[str, Any]:
        return self._update_column("datetime", **kwargs)

    # ---------------------------------------------------------------- indexes
    def get_index(
        self, database_id: str, collection_id: str, key: str
    ) -> dict[str, Any]:
        return self._tables.get_index(database_id, collection_id, key)

    def create_index(
        self,
        database_id: str,
        collection_id: str,
        key: str,
        type: str,
        attributes: list[str],
        orders: list[str] | None = None,
    ) -> dict[str, Any]:
        return self._tables.create_index(
            database_id,
            collection_id,
            key,
            type,
            columns=attributes,
            orders=orders,
        )

    # ------------------------------------------------------------------- rows
    @staticmethod
    def _as_document(payload: Any) -> Any:
        if not isinstance(payload, dict):
            return payload
        if "rows" in payload and "documents" not in payload:
            payload = dict(payload)
            payload["documents"] = payload.pop("rows")
        return payload

    def create_document(
        self,
        database_id: str,
        collection_id: str,
        document_id: str,
        data: dict[str, Any],
        permissions: list[str] | None = None,
        transaction_id: str | None = None,
    ) -> dict[str, Any]:
        return self._as_document(
            self._tables.create_row(
                database_id,
                collection_id,
                document_id,
                data,
                permissions=permissions,
                transaction_id=transaction_id,
            )
        )

    def get_document(
        self,
        database_id: str,
        collection_id: str,
        document_id: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self._as_document(
            self._tables.get_row(database_id, collection_id, document_id, **kwargs)
        )

    def list_documents(
        self, database_id: str, collection_id: str, **kwargs: Any
    ) -> dict[str, Any]:
        return self._as_document(
            self._tables.list_rows(database_id, collection_id, **kwargs)
        )

    def update_document(
        self,
        database_id: str,
        collection_id: str,
        document_id: str,
        data: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self._as_document(
            self._tables.update_row(
                database_id,
                collection_id,
                document_id,
                data=data,
                **kwargs,
            )
        )

    def delete_document(
        self,
        database_id: str,
        collection_id: str,
        document_id: str,
        transaction_id: str | None = None,
    ) -> dict[str, Any]:
        return self._as_document(
            self._tables.delete_row(
                database_id,
                collection_id,
                document_id,
                transaction_id=transaction_id,
            )
        )

    def delete_documents(
        self,
        database_id: str,
        collection_id: str,
        queries: list[str] | None = None,
        transaction_id: str | None = None,
    ) -> dict[str, Any]:
        return self._as_document(
            self._tables.delete_rows(
                database_id,
                collection_id,
                queries=queries,
                transaction_id=transaction_id,
            )
        )

    def upsert_document(
        self,
        database_id: str,
        collection_id: str,
        document_id: str,
        data: dict[str, Any],
        permissions: list[str] | None = None,
        transaction_id: str | None = None,
    ) -> dict[str, Any]:
        return self._as_document(
            self._tables.upsert_row(
                database_id,
                collection_id,
                document_id,
                data=data,
                permissions=permissions,
                transaction_id=transaction_id,
            )
        )


__all__ = ["TablesDBDatabasesAdapter"]
