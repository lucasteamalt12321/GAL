"""Supabase-py compatibility shim backed by Appwrite Databases.

This is a pragmatic migration layer: it covers the query-builder patterns used by
GAL services (table select/insert/update/delete, basic filters, rpc/storage stubs).
It is not a full PostgREST emulator; complex RPC/business logic should be moved to
Appwrite Functions or Python services during follow-up migration.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from app.config import get_settings
from app.database.appwrite import bucket_id, database_id, get_databases, get_storage

try:
    from appwrite.query import Query
    from appwrite.exception import AppwriteException
    from appwrite.id import ID
except Exception:  # pragma: no cover
    Query = None
    AppwriteException = Exception
    ID = None


@dataclass
class ExecResult:
    data: Any
    count: int | None = None


class _TableQuery:
    def __init__(self, client: "AppwriteCompatClient", table: str):
        self.client = client
        self.table = table
        self._op = "select"
        self._select = "*"
        self._filters: list[Any] = []
        self._orders: list[Any] = []
        self._limit: int | None = None
        self._offset: int | None = None
        self._payload: Any = None
        self._maybe_single = False
        self._single = False
        self._count: str | None = None

    # Query builder API
    def select(self, fields: str = "*", count: str | None = None):
        self._op = "select" if self._op == "select" else self._op
        self._select = fields
        self._count = count
        return self

    def eq(self, field: str, value: Any):
        self._filters.append(("eq", field, value))
        return self

    def neq(self, field: str, value: Any):
        self._filters.append(("neq", field, value))
        return self

    def in_(self, field: str, values: list[Any]):
        self._filters.append(("in", field, values))
        return self

    def ilike(self, field: str, pattern: str):
        self._filters.append(("ilike", field, pattern))
        return self

    def is_(self, field: str, value: Any):
        self._filters.append(("is", field, value))
        return self

    def not_(self):
        return _NotProxy(self)

    def order(self, field: str, desc: bool = False):
        self._orders.append((field, desc))
        return self

    def limit(self, n: int):
        self._limit = n
        return self

    def range(self, start: int, end: int):
        self._offset = start
        self._limit = end - start + 1
        return self

    def maybe_single(self):
        self._maybe_single = True
        self._limit = 1
        return self

    def single(self):
        self._single = True
        self._limit = 1
        return self

    def insert(self, payload: Any):
        self._op = "insert"
        self._payload = payload
        return self

    def update(self, payload: Any):
        self._op = "update"
        self._payload = payload
        return self

    def delete(self):
        self._op = "delete"
        return self

    def upsert(self, payload: Any, **_kwargs):
        self._op = "upsert"
        self._payload = payload
        return self

    def execute(self) -> ExecResult:
        return self.client._execute(self)


class _NotProxy:
    def __init__(self, q: _TableQuery):
        self.q = q

    def is_(self, field: str, value: Any):
        self.q._filters.append(("not_is", field, value))
        return self.q

    def eq(self, field: str, value: Any):
        self.q._filters.append(("neq", field, value))
        return self.q


class _RPCQuery:
    def __init__(self, client: "AppwriteCompatClient", name: str, params: dict[str, Any] | None):
        self.client = client
        self.name = name
        self.params = params or {}

    def execute(self) -> ExecResult:
        return self.client._execute_rpc(self.name, self.params)


class _StorageBucket:
    def __init__(self, client: "AppwriteCompatClient", bucket: str):
        self.client = client
        self.bucket = bucket

    def create_signed_url(self, path: str, expires_in: int) -> dict[str, Any]:
        # Appwrite storage uses file view/download URLs; for private bucket we return
        # a view URL with project key context handled by server-side proxy in follow-up.
        # Keep shape compatible with supabase-py: {"signedURL": ...}
        settings = get_settings()
        url = f"{settings.appwrite_endpoint}/storage/buckets/{self.bucket}/files/{_file_id(path)}/view?project={settings.appwrite_project_id}"
        return {"signedURL": url, "signedUrl": url}

    def upload(self, path: str, content: bytes, file_options: dict[str, Any] | None = None):
        storage = get_storage()
        file_id = _file_id(path)
        # Appwrite SDK expects InputFile; defer to bytes upload via create_file.
        from appwrite.input_file import InputFile

        input_file = InputFile.from_bytes(content, filename=path.rsplit("/", 1)[-1], mime_type=(file_options or {}).get("content-type"))
        try:
            return storage.create_file(self.bucket, file_id, input_file)
        except Exception:
            # Fallback: if ID exists, replace
            try:
                storage.delete_file(self.bucket, file_id)
            except Exception:
                pass
            return storage.create_file(self.bucket, file_id, input_file)

    def remove(self, paths: list[str]):
        storage = get_storage()
        out = []
        for p in paths:
            try:
                storage.delete_file(self.bucket, _file_id(p))
                out.append({"path": p})
            except Exception:
                out.append({"path": p, "error": "not_found"})
        return out

    def download(self, path: str) -> bytes:
        storage = get_storage()
        return storage.get_file_download(self.bucket, _file_id(path))


class _StorageCompat:
    def __init__(self, client: "AppwriteCompatClient"):
        self.client = client

    def from_(self, bucket: str) -> _StorageBucket:
        return _StorageBucket(self.client, bucket)


class _AuthCompat:
    """Minimal auth compat. Full auth migration requires Appwrite Auth integration."""

    def __init__(self, client: "AppwriteCompatClient"):
        self.client = client
        self.admin = self

    def get_user(self, jwt: str | None = None):
        raise NotImplementedError("Appwrite auth compat: get_user not yet wired; keep AUTH_BACKEND=supabase during phased migration")

    def get_user_by_id(self, uid: str):
        raise NotImplementedError("Appwrite auth compat: admin.get_user_by_id not yet wired")

    def sign_in_with_password(self, creds: dict[str, Any]):
        raise NotImplementedError("Appwrite auth compat: sign_in_with_password not yet wired")

    def sign_up(self, creds: dict[str, Any]):
        raise NotImplementedError("Appwrite auth compat: sign_up not yet wired")

    def sign_out(self):
        return None

    def set_session(self, access_token: str, refresh_token: str):
        self.client.access_token = access_token
        self.client.refresh_token = refresh_token
        return None


class AppwriteCompatClient:
    def __init__(self):
        self.access_token: str | None = None
        self.refresh_token: str | None = None
        self.storage = _StorageCompat(self)
        self.auth = _AuthCompat(self)

    def table(self, name: str) -> _TableQuery:
        return _TableQuery(self, name)

    def rpc(self, name: str, params: dict[str, Any] | None = None) -> _RPCQuery:
        return _RPCQuery(self, name, params)

    # --- internals ---
    def _collection(self, table: str) -> str:
        # public_achievements view maps to achievements collection for read compat
        if table == "public_achievements":
            return "achievements"
        return table

    def _execute(self, q: _TableQuery) -> ExecResult:
        db = database_id()
        coll = self._collection(q.table)
        databases = get_databases()

        if q._op == "insert":
            rows = q._payload if isinstance(q._payload, list) else [q._payload]
            out = [self._insert_one(databases, db, coll, row) for row in rows]
            return ExecResult(out if isinstance(q._payload, list) else out)

        if q._op in {"update", "delete"}:
            docs = self._select_docs(databases, db, coll, q)
            out = []
            for doc in docs:
                doc_id = doc["$id"]
                if q._op == "delete":
                    databases.delete_document(db, coll, doc_id)
                    out.append(self._doc_to_row(doc))
                else:
                    updated = databases.update_document(db, coll, doc_id, data=q._payload or {})
                    out.append(self._doc_to_row(updated))
            return ExecResult(out)

        if q._op == "upsert":
            # Simple upsert: try create, fallback update by $id
            payload = q._payload
            rows = payload if isinstance(payload, list) else [payload]
            out = []
            for row in rows:
                doc_id = row.get("$id") or row.get("id") or row.get(f"{coll[:-1]}_id") or ID.unique()
                doc_id = str(doc_id)[:36]
                try:
                    created = databases.create_document(db, coll, doc_id, data=row)
                    out.append(self._doc_to_row(created))
                except Exception:
                    updated = databases.update_document(db, coll, doc_id, data=row)
                    out.append(self._doc_to_row(updated))
            return ExecResult(out if isinstance(payload, list) else out)

        # select
        docs = self._select_docs(databases, db, coll, q)
        rows = [self._doc_to_row(d) for d in docs]
        count = len(rows) if q._count else None
        if q._maybe_single:
            return ExecResult(rows[0] if rows else None, count)
        if q._single:
            if not rows:
                raise Exception("Single row not found")
            return ExecResult(rows[0], count)
        return ExecResult(rows, count)

    def _select_docs(self, databases, db: str, coll: str, q: _TableQuery) -> list[dict[str, Any]]:
        queries: list[str] = []
        for f in q._filters:
            kind = f[0]
            if kind == "eq":
                queries.append(Query.equal(self._field(coll, f[1]), [f[2]]))
            elif kind == "neq":
                queries.append(Query.not_equal(self._field(coll, f[1]), [f[2]]))
            elif kind == "in":
                queries.append(Query.equal(self._field(coll, f[1]), list(f[2])))
            elif kind == "ilike":
                # Appwrite has search/contains; ilike %x% -> contains
                pat = str(f[2]).strip("%")
                queries.append(Query.contains(self._field(coll, f[1]), [pat]))
            elif kind == "is":
                if f[2] is None:
                    queries.append(Query.is_null(self._field(coll, f[1])))
            elif kind == "not_is":
                if f[2] is None:
                    queries.append(Query.is_not_null(self._field(coll, f[1])))
        for field, desc in q._orders:
            queries.append(Query.order_desc(self._field(coll, field)) if desc else Query.order_asc(self._field(coll, field)))
        if q._limit is not None:
            queries.append(Query.limit(q._limit))
        if q._offset is not None:
            queries.append(Query.offset(q._offset))
        res = databases.list_documents(db, coll, queries=queries)
        docs = res.get("documents", []) if isinstance(res, dict) else getattr(res, "documents", [])
        # Normalize to dicts
        out = []
        for d in docs:
            if isinstance(d, dict):
                out.append(d)
            else:
                out.append(dict(d))
        return out

    def _field(self, coll: str, field: str) -> str:
        # Map common PK names to migration attributes
        pk_map = {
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
        if field == "id" and coll in pk_map:
            return pk_map[coll]
        return field

    def _doc_to_row(self, doc: dict[str, Any]) -> dict[str, Any]:
        row = dict(doc)
        # reverse-map id attr to id for compatibility
        coll = None
        # not known here; best-effort: if *_id attr exists and id missing, copy
        for k, v in list(row.items()):
            if k.endswith("_id") and k not in {"user_id", "creator_id", "category_id", "achievement_id", "completion_id", "reporter_id", "moderator_id", "resolved_by", "applicant_id", "actor_id", "expert_id"}:
                # heuristic: primary *_id like achievement_id -> id
                pass
        # generic mapping by known names
        pk_attrs = ["achievement_id", "completion_id", "proof_id", "evaluation_id", "review_id", "report_id", "identity_id", "application_id", "request_id", "event_id", "fingerprint_id", "category_id"]
        if "id" not in row:
            for pk in pk_attrs:
                if pk in row and isinstance(row[pk], int):
                    row["id"] = row[pk]
                    break
        # profile id
        if "user_id" in row and "id" not in row:
            row["id"] = row["user_id"]
        # strip Appwrite metadata noise? keep it harmless
        return row

    def _insert_one(self, databases, db: str, coll: str, row: dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        # pick document id
        pk_guess = data.get("id") or data.get("user_id") or data.get("code") or data.get("token") or data.get("achievement_id")
        doc_id = str(pk_guess)[:36] if pk_guess else ID.unique()
        # map id -> id_attr if needed
        mapped = self._map_row_to_doc(coll, data)
        created = databases.create_document(db, coll, doc_id, data=mapped)
        return self._doc_to_row(created)

    def _map_row_to_doc(self, coll: str, row: dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        pk_map = {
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
        if "id" in data and coll in pk_map:
            data.setdefault(pk_map[coll], data.pop("id"))
        # remove unknown Appwrite system fields
        data.pop("$id", None)
        return data

    def _execute_rpc(self, name: str, params: dict[str, Any]) -> ExecResult:
        # Read RPCs can be approximated by collection queries; write RPCs require
        # Appwrite Functions / backend logic. We fail clearly for unsupported ones.
        if name in {"achievement_completers", "user_completed_achievements", "player_leaderboard", "player_leaderboard_page", "player_leaderboard_search_page"}:
            # Minimal fallback: return empty/approximate result to avoid hard crash during migration.
            # Proper implementation: move SQL logic to Appwrite Function or service-layer aggregation.
            return ExecResult([])
        raise NotImplementedError(
            f"RPC '{name}' is not implemented in Appwrite compat layer. "
            "Migrate this RPC to an Appwrite Function or Python service logic."
        )


def _file_id(path: str) -> str:
    # Deterministic, Appwrite-safe file id from storage path
    raw = "f_" + hashlib.sha1(path.encode("utf-8")).hexdigest()[:35]
    return raw[:36]


def new_appwrite_compat_client() -> AppwriteCompatClient:
    return AppwriteCompatClient()
