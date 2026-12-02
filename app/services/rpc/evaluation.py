"""RPC оценок сложности и модерации завершения."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.database.results import ExecResult
from app.services.rpc import runtime as d


def _recompute(client) -> None:
    from app.services.rpc import ranking

    ranking.recompute_ranks(client, {})


def submit_evaluation(client, params: Mapping[str, Any]) -> ExecResult:
    user_id = d._require_actor(client, params)
    achievement_id = d._as_int(params.get("p_achievement_id"))
    position = d._as_int(params.get("p_harder_count"))
    if achievement_id is None or position is None:
        d._fail("INVALID_POSITION", "22023")
    position = max(1, min(10, position))
    achievement = d._find_one(client, "achievements", [("id", achievement_id)])
    if achievement is None:
        d._fail("ACHIEVEMENT_NOT_FOUND", "23503")
    if str(achievement.get("creator_id")) == user_id:
        d._fail("SELF_EVALUATION", "23514")
    existing = d._find_one(
        client,
        "evaluations",
        [("achievement_id", achievement_id), ("user_id", user_id)],
    )
    if existing is not None:
        d._fail("ALREADY_EVALUATED", "23505")
    now = d._now_iso()
    created = d._insert_row(
        client,
        "evaluations",
        {
            "achievement_id": achievement_id,
            "user_id": user_id,
            "position": position,
            "locked": False,
            "created_at": now,
            "updated_at": now,
        },
    )
    payload = {"achievement_id": achievement_id, "position": position}
    d._register_submission_fingerprint(
        client,
        submission_type="evaluation",
        submitter_id=user_id,
        submission_id=d._row_id(created, "id") or 0,
        attempt_no=1,
        payload=payload,
    )
    _recompute(client)
    return ExecResult([created])


def apply_completion_evaluation(client, params: Mapping[str, Any]) -> ExecResult:
    d._require_moderator(client)
    completion_id = d._as_int(params.get("p_completion_id"))
    if completion_id is None:
        d._fail("COMPLETION_NOT_FOUND", "22023")
    completion = d._find_one(client, "achievement_completions", [("id", completion_id)])
    if completion is None:
        d._fail("COMPLETION_NOT_FOUND", "22023")
    updated = d._update_row(
        client,
        "achievement_completions",
        "id",
        completion_id,
        {"status": "approved", "approved_at": d._now_iso()},
    )
    d._insert_row(
        client,
        "moderation_reviews",
        {
            "completion_id": completion_id,
            "achievement_id": completion.get("achievement_id"),
            "moderator_id": d._resolve_actor(client, params),
            "decision": "approved",
            "created_at": d._now_iso(),
        },
    )
    _recompute(client)
    return ExecResult(updated)
