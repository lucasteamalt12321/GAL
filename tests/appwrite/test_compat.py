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
    assert result.data[0]["id"] == 5
    assert fake_db.data["id_counters"]["achievements"]["next_value"] == 6


def test_stale_counter_skips_existing_ids(fake_db):
    # Счётчик отстал от реальных id: insert должен перепрыгнуть занятые id.
    fake_db.data["id_counters"]["achievements"]["next_value"] = 1
    original_create = fake_db.create_document

    def create_document(db, coll, doc_id, data):
        if coll == "achievements" and doc_id in fake_db.data.get("achievements", {}):
            raise AppwriteException(
                f"Row with the requested ID '{doc_id}' already exists.",
                code=409,
            )
        return original_create(db, coll, doc_id, data)

    fake_db.create_document = create_document
    client = compat.AppwriteCompatClient()
    result = client.table("achievements").insert({"title": "Gamma"}).execute()
    assert result.data[0]["id"] == 3
    assert fake_db.data["achievements"]["3"]["title"] == "Gamma"
    assert fake_db.data["id_counters"]["achievements"]["next_value"] == 4


def test_missing_counter_starts_after_max_existing_id(fake_db):
    fake_db.data["id_counters"].pop("achievements")
    client = compat.AppwriteCompatClient()
    result = client.table("achievements").insert({"title": "Gamma"}).execute()
    assert result.data[0]["id"] == 3
    assert fake_db.data["id_counters"]["achievements"]["next_value"] == 4


def test_upsert_by_on_conflict_updates_existing(fake_db):
    client = compat.AppwriteCompatClient()
    result = (
        client.table("achievements")
        .upsert({"title": "Alpha updated", "id": 1}, on_conflict="id")
        .execute()
    )
    assert result.data[0]["title"] == "Alpha updated"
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


def test_view_orders_and_paginates_client_side(fake_db):
    client = compat.AppwriteCompatClient()
    result = (
        client.table("public_achievements")
        .select("id", count="exact")
        .eq("in_leaderboard", True)
        .order("sort_strength", desc=True, nullsfirst=False)
        .order("average_position", nullsfirst=False)
        .order("rank", nullsfirst=False)
        .order("id")
        .range(0, 0)
        .execute()
    )
    # count считается до пагинации, а сортировка не уходит в Appwrite:
    # вычисляемого sort_strength в схеме нет.
    assert result.count == 1
    assert [row["id"] for row in result.data] == [2]
    sent = [json.loads(q) for call in fake_db.calls for q in (call[2] or [])]
    assert not any(q["method"] in {"orderAsc", "orderDesc"} for q in sent)


def test_not_is_property_filters_nulls(fake_db):
    client = compat.AppwriteCompatClient()
    result = client.table("achievements").select("id").not_.is_("rank", None).execute()
    assert [row["id"] for row in result.data] == [2]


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


def test_insert_uses_primary_field_without_numeric_id(fake_db):
    client = compat.AppwriteCompatClient()
    result = (
        client.table("achievement_temporary_ratings")
        .insert(
            {
                "achievement_id": 7,
                "application_id": 3,
                "strength": 1.0,
                "rating": 1200.0,
            }
        )
        .execute()
    )
    assert result.data[0]["achievement_id"] == 7
    stored = fake_db.data["achievement_temporary_ratings"]["7"]
    assert "id" not in stored
    assert stored["application_id"] == 3


def test_apply_temporary_ratings_clears_ineligible_and_preserves_fresh(fake_db):
    from app.services.rpc import top5 as top5_rpc

    fake_db.data["achievements"]["1"].update(
        {"status": "published", "evaluation_count": 0, "rank": None}
    )
    fake_db.data["achievements"].update(
        {
            "2": {
                "$id": "2",
                "id": 2,
                "title": "Beta",
                "status": "published",
                "evaluation_count": 3,
                "rank": None,
                "ranking_status": "ranked",
            },
        }
    )
    fake_db.data["top5_applications"] = {
        "1": {
            "$id": "1",
            "id": 1,
            "achievement_id": 1,
            "status": "approved",
        },
        "2": {
            "$id": "2",
            "id": 2,
            "achievement_id": 2,
            "status": "approved",
        },
    }
    fake_db.data["achievement_temporary_ratings"] = {
        "1": {
            "$id": "1",
            "achievement_id": 1,
            "application_id": 1,
            "strength": 1.0,
            "rating": 1200.0,
        },
        "2": {
            "$id": "2",
            "achievement_id": 2,
            "application_id": 2,
            "strength": 2.0,
            "rating": 1300.0,
        },
    }
    client = compat.AppwriteCompatClient()

    # Пустой payload: eligible-строка без обновления сохраняется, а строка
    # потерявшего право достижения (3 оценки) удаляется.
    top5_rpc.apply_temporary_ratings(client, {"p_ratings": []})
    remaining = fake_db.data["achievement_temporary_ratings"]
    assert set(remaining) == {"1"}

    top5_rpc.apply_temporary_ratings(
        client,
        {
            "p_ratings": [
                {
                    "achievement_id": 1,
                    "application_id": 1,
                    "strength": 1.5,
                    "rating": 1250.0,
                    "evaluator_count": 1,
                    "ordinary_evaluation_count": 0,
                }
            ]
        },
    )
    assert remaining["1"]["strength"] == 1.5
    assert remaining["1"]["rating"] == 1250.0


def test_convert_claims_after_third_logs_status_change(fake_db):
    from app.services.rpc import top5 as top5_rpc

    fake_db.data["top5_applications"] = {
        "5": {
            "$id": "5",
            "id": 5,
            "achievement_id": 1,
            "status": "approved",
            "decision_reason": "",
        },
        "6": {
            "$id": "6",
            "id": 6,
            "achievement_id": 1,
            "status": "rejected",
            "decision_reason": "no",
        },
    }
    client = compat.AppwriteCompatClient()

    converted = top5_rpc.convert_claims_after_third(client, 1, "user-1")

    assert converted == 1
    application = fake_db.data["top5_applications"]["5"]
    assert application["status"] == "converted"
    assert application["converted_at"]
    assert application["decision_reason"] == top5_rpc.CONVERT_REASON
    assert fake_db.data["top5_applications"]["6"]["status"] == "rejected"
    events = client.table("top5_events").select("*").execute().data
    assert len(events) == 1
    assert events[0]["event_type"] == "status_changed"
    assert events[0]["payload"]["to"] == "converted"
    assert events[0]["actor_id"] == "user-1"
