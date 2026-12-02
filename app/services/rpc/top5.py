"""RPC временного top-5 рейтинга."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.database.results import ExecResult
from app.services.rpc import runtime as d


def apply_temporary_ratings(client, params: Mapping[str, Any]) -> ExecResult:
    d._require_service_role(client)
    ratings = params.get("p_ratings") or []
    if isinstance(ratings, str):
        import json

        ratings = json.loads(ratings)
    if not isinstance(ratings, list):
        d._fail("INVALID_RATINGS", "22023")
    upserted = 0
    for item in ratings:
        if not isinstance(item, Mapping):
            continue
        achievement_id = d._as_int(item.get("achievement_id"))
        if achievement_id is None:
            continue
        payload = {
            "achievement_id": achievement_id,
            "application_id": item.get("application_id"),
            "strength": item.get("strength"),
            "rating": item.get("rating"),
            "evaluator_count": item.get("evaluator_count"),
            "ordinary_evaluation_count": item.get("ordinary_evaluation_count"),
            "computed_at": item.get("computed_at") or d._now_iso(),
        }
        existing = d._find_one(
            client,
            "achievement_temporary_ratings",
            [("achievement_id", achievement_id)],
        )
        if existing is None:
            d._insert_row(client, "achievement_temporary_ratings", payload)
        else:
            d._update_row(
                client,
                "achievement_temporary_ratings",
                "achievement_id",
                achievement_id,
                payload,
            )
        upserted += 1
    return d._scalar_result("apply_temporary_ratings", upserted)
