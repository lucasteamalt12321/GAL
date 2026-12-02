"""Тесты Supabase-совместимого адаптера на фейковом Appwrite SDK."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from appwrite.exception import AppwriteException

from app.database import appwrite_compat as compat


class FakeDatabases:
    def __init__(self, data: dict[str, dict[str, dict]]):
        self.data = data
        self.calls: list[tuple] = []

    def _documents(self, coll: str) -> list[dict]:
        return [dict(doc) for doc in self.data.get(coll, {}).values()]

    def list_documents(self, db, coll, queries=None):
        self.calls.append(("list", coll, queries))
        queries = [json.loads(q) for q in (queries or [])]
        docs = self._documents(coll)
        for q in queries:
            method = q["method"]
            attribute = q.get("attribute")
            values = q.get("values", [])
            if method == "equal":
                docs = [d for d in docs if d.get(attribute) in values]
            elif method == "not_equal":
                docs = [d for d in docs if d.get(attribute) not in values]
            elif method == "isNull":
                docs = [d for d in docs if d.get(attribute) is None]
            elif method == "isNotNull":
                docs = [d for d in docs if d.get(attribute) is not None]
            elif method in {
                "greaterThanEqual",
                "greaterThan",
                "lessThan",
                "lessThanEqual",
            }:

                def compare(value, _method=method, _values=values):
                    if value is None:
                        return False
                    if _method == "greaterThanEqual":
                        return value >= _values[0]
                    if _method == "greaterThan":
                        return value > _values[0]
                    if _method == "lessThan":
                        return value < _values[0]
                    return value <= _values[0]

                docs = [d for d in docs if compare(d.get(attribute))]
            elif method in {"orderAsc", "orderDesc"}:
                docs.sort(
                    key=lambda d: (d.get(attribute) is None, d.get(attribute)),
                    reverse=method == "orderDesc",
                )
        total = len(docs)
        for q in queries:
            if q["method"] == "offset":
                docs = docs[q["values"][0] :]
            elif q["method"] == "limit":
                docs = docs[: q["values"][0]]
        return {"documents": docs, "total": total}

    def create_document(self, db, coll, doc_id, data):
        self.calls.append(("create", coll, doc_id, data))
        doc = {"$id": doc_id, **data}
        self.data.setdefault(coll, {})[doc_id] = doc
        return dict(doc)

    def update_document(self, db, coll, doc_id, data):
        self.calls.append(("update", coll, doc_id, data))
        doc = self.data[coll][doc_id]
        doc.update(data)
        return dict(doc)

    def delete_document(self, db, coll, doc_id):
        self.calls.append(("delete", coll, doc_id))
        self.data[coll].pop(doc_id, None)

    def get_document(self, db, coll, doc_id):
        try:
            return dict(self.data[coll][doc_id])
        except KeyError as exc:
            raise AppwriteException("not found", code=404) from exc


@pytest.fixture
def fake_db(monkeypatch):
    data = {
        "id_counters": {"achievements": {"$id": "achievements", "next_value": 5}},
        "achievements": {
            "1": {
                "$id": "1",
                "id": 1,
                "title": "Alpha",
                "status": "published",
                "category_id": 2,
                "creator_id": 10,
                "evaluation_count": 0,
                "bt_strength": 0.5,
                "rank": None,
                "ranking_status": "unranked",
            },
            "2": {
                "$id": "2",
                "id": 2,
                "title": "Beta",
                "status": "published",
                "category_id": 2,
                "creator_id": 10,
                "evaluation_count": 1,
                "bt_strength": 0.7,
                "rank": 1,
                "ranking_status": "ranked",
            },
        },
        "categories": {"2": {"$id": "2", "id": 2, "name": "Сила", "slug": "strength"}},
        "profiles": {"10": {"$id": "10", "id": "10", "username": "tester"}},
        "achievement_temporary_ratings": {},
        "top5_applications": {},
        "oauth_codes": {
            "abc": {
                "$id": "abc",
                "code_hash": "abc",
                "used_at": None,
                "expires_at": 100,
            },
            "def": {"$id": "def", "code_hash": "def", "used_at": 50, "expires_at": 100},
        },
    }
    db = FakeDatabases(data)
    settings = SimpleNamespace(
        appwrite_key="test-secret",
        app_url="https://gal.test",
        appwrite_database_id="gal",
        appwrite_storage_bucket_id="proofs",
    )
    monkeypatch.setattr(compat, "get_databases", lambda: db)
    monkeypatch.setattr(compat, "get_settings", lambda: settings)
    return db


def test_select_count_is_exact_and_limit_applied(fake_db):
    client = compat.AppwriteCompatClient()
    result = (
        client.table("achievements")
        .select("id", count="exact")
        .eq("status", "published")
        .limit(1)
        .execute()
    )
    assert result.count == 2
    assert len(result.data) == 1


def test_gte_and_order(fake_db):
    client = compat.AppwriteCompatClient()
    result = (
        client.table("achievements")
        .select("id")
        .gte("evaluation_count", 1)
        .order("bt_strength", desc=True)
        .execute()
    )
    assert [row["id"] for row in result.data] == [2]


def test_ilike_is_case_insensitive(fake_db):
    client = compat.AppwriteCompatClient()
    result = client.table("achievements").select("id").ilike("title", "%alp%").execute()
    assert [row["id"] for row in result.data] == [1]


def test_is_null_accepts_string_null(fake_db):
    client = compat.AppwriteCompatClient()
    result = (
        client.table("oauth_codes").select("code_hash").is_("used_at", "null").execute()
    )
    assert [row["code_hash"] for row in result.data] == ["abc"]


def test_insert_generates_business_id(fake_db):
    client = compat.AppwriteCompatClient()
    result = client.table("achievements").insert({"title": "Gamma"}).execute()
    assert result.data["id"] == 5
    assert fake_db.data["id_counters"]["achievements"]["next_value"] == 6


def test_upsert_by_on_conflict_updates_existing(fake_db):
    client = compat.AppwriteCompatClient()
    result = (
        client.table("achievements")
        .upsert({"title": "Alpha updated", "id": 1}, on_conflict="id")
        .execute()
    )
    assert result.data["title"] == "Alpha updated"
    assert len(fake_db.data["achievements"]) == 2


def test_embedded_relation(fake_db):
    client = compat.AppwriteCompatClient()
    result = (
        client.table("achievements")
        .select("id,category:categories(id,name,slug)")
        .eq("id", 1)
        .execute()
    )
    assert result.data[0]["category"] == {"id": 2, "name": "Сила", "slug": "strength"}


def test_view_enrichment(fake_db):
    client = compat.AppwriteCompatClient()
    result = (
        client.table("public_achievements")
        .select("id,is_temporary,in_leaderboard,sort_strength")
        .execute()
    )
    rows = {row["id"]: row for row in result.data}
    assert rows[1]["is_temporary"] is False
    assert rows[1]["in_leaderboard"] is False
    assert rows[2]["in_leaderboard"] is True
    assert rows[2]["sort_strength"] == 0.7


def test_signed_url_is_internal_and_signed(fake_db):
    client = compat.AppwriteCompatClient()
    url = client.storage.from_("proofs").create_signed_url("user/1/file.png", 60)[
        "signedURL"
    ]
    parsed = urlparse(url)
    params = parse_qs(parsed.query)
    assert parsed.path.startswith("/storage/proofs/")
    assert "sig" in params and len(params["sig"][0]) == 32
    assert int(params["expires"][0]) > time.time()
    assert "test-secret" not in url


def test_rpc_delegates_to_python_dispatch(fake_db, monkeypatch):
    calls = []

    def fake_dispatch(name, params, client):
        calls.append((name, params, client))
        return compat.ExecResult([{"ok": True}])

    monkeypatch.setattr("app.services.rpc.dispatch_rpc", fake_dispatch)
    client = compat.AppwriteCompatClient()
    result = client.rpc("recompute_ranks", {}).execute()
    assert result.data == [{"ok": True}]
    assert calls[0][0] == "recompute_ranks"
    assert calls[0][2] is client
