"""RPC оценок сложности и модерации завершения.

Повторяет SQL-функции ``submit_evaluation`` (миграция 029) и
``apply_completion_evaluation`` (миграция 022), включая сдвиг личной шкалы,
пересчёт ``evaluation_count``/``average_position``, перевод в ``ranked`` и
пересчёт рангов.
"""

from __future__ import annotations

import random
from collections.abc import Mapping
from typing import Any

from app.database.results import ExecResult
from app.services.rpc import runtime as d

RANKED_THRESHOLD = 2
CONVERT_THRESHOLD = 3


def _recompute(client) -> None:
    from app.services.rpc import ranking

    ranking.recompute_ranks(client, {})


def _next_rank(client) -> int:
    rows = d._fetch_all(client, "achievements", "rank")
    values = [d._as_int(row.get("rank")) for row in rows]
    return max((value for value in values if value is not None), default=0) + 1


def _place_in_scale(
    client,
    *,
    user_id: str,
    achievement_id: int,
    harder_count: int,
    evaluations: list[dict],
) -> tuple[int, list[dict]]:
    """Сдвинуть личную шкалу и вернуть позицию новой оценки.

    ``evaluations`` — все оценки пользователя. Порядок операций совпадает с
    SQL: сначала закрываем дырку от старой позиции, затем раздвигаем оценки
    начиная с новой позиции.
    """
    for_user = [row for row in evaluations if str(row.get("user_id")) == str(user_id)]
    existing = next(
        (row for row in for_user if int(row.get("achievement_id")) == achievement_id),
        None,
    )
    others = [
        row for row in for_user if int(row.get("achievement_id")) != achievement_id
    ]
    old_position = d._as_int(existing.get("position")) if existing else None
    new_position = min(max(int(harder_count), 0), len(others)) + 1

    for row in others:
        position = d._as_int(row.get("position")) or 0
        if old_position is not None and position > old_position:
            position -= 1
        if position >= new_position:
            position += 1
        if position != (d._as_int(row.get("position")) or 0):
            d._update_row(
                client,
                "evaluations",
                "id",
                row["id"],
                {"position": position, "updated_at": d._now_iso()},
            )
            row["position"] = position
    return new_position, existing


def _store_evaluation(
    client,
    *,
    achievement_id: int,
    user_id: str,
    position: int,
    existing: dict | None,
) -> dict:
    now = d._now_iso()
    if existing is not None:
        updated = d._update_row(
            client,
            "evaluations",
            "id",
            existing["id"],
            {"position": position, "locked": False, "updated_at": now},
        )
        return updated[0] if updated else {**existing, "position": position}
    return d._insert_row(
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


def _refresh_achievement_stats(
    client,
    *,
    achievement_id: int,
    ranking_status: str | None,
    actor_id: str | None = None,
) -> tuple[int, float | None, str | None]:
    """Пересчитать агрегаты достижения и при необходимости открыть рейтинг."""
    rows = [
        row
        for row in d._fetch_all(client, "evaluations", "achievement_id,position")
        if int(row.get("achievement_id") or 0) == achievement_id
    ]
    count = len(rows)
    average = (
        round(sum(float(row.get("position") or 0) for row in rows) / count, 10)
        if count
        else None
    )
    payload: dict[str, Any] = {
        "evaluation_count": count,
        "average_position": average,
    }
    if count >= RANKED_THRESHOLD and ranking_status != "ranked":
        payload["ranking_status"] = "ranked"
        payload["rank_order"] = random.random()
        payload["rank"] = _next_rank(client)
        ranking_status = "ranked"
    d._update_row(client, "achievements", "id", achievement_id, payload)
    if count >= CONVERT_THRESHOLD:
        from app.services.rpc import top5 as top5_rpc

        top5_rpc.convert_claims_after_third(client, achievement_id, actor_id)
    return count, average, ranking_status


def submit_evaluation(client, params: Mapping[str, Any]) -> ExecResult:
    user_id = d._require_actor(client, params)
    achievement_id = d._as_int(params.get("p_achievement_id"))
    if achievement_id is None:
        d._fail("NOT_FOUND", "23503")
    harder_count = d._as_int(params.get("p_harder_count")) or 0

    achievement = d._find_one(client, "achievements", [("id", achievement_id)])
    if achievement is None or achievement.get("status") != "published":
        d._fail("NOT_APPROVED", "23514")

    approved = d._select_rows(
        client,
        "achievement_completions",
        filters=[
            ("achievement_id", achievement_id),
            ("user_id", user_id),
            ("status", "approved"),
        ],
        limit=1,
    )
    if not approved:
        d._fail("NOT_APPROVED", "23514")

    evaluations = d._fetch_all(
        client, "evaluations", "id,achievement_id,user_id,position,locked"
    )

    position, existing = _place_in_scale(
        client,
        user_id=user_id,
        achievement_id=achievement_id,
        harder_count=harder_count,
        evaluations=evaluations,
    )
    _store_evaluation(
        client,
        achievement_id=achievement_id,
        user_id=user_id,
        position=position,
        existing=existing,
    )
    count, average, ranking_status = _refresh_achievement_stats(
        client,
        achievement_id=achievement_id,
        ranking_status=achievement.get("ranking_status"),
        actor_id=user_id,
    )
    _recompute(client)
    return ExecResult(
        [
            {
                "achievement_id": achievement_id,
                "evaluation_count": count,
                "average_position": average,
                "ranking_status": ranking_status,
                "my_position": position,
            }
        ]
    )


def apply_completion_evaluation(client, params: Mapping[str, Any]) -> ExecResult:
    d._require_moderator(client)
    completion_id = d._as_int(params.get("p_completion_id"))
    if completion_id is None:
        return d._scalar_result("apply_completion_evaluation", False)
    completion = d._find_one(client, "achievement_completions", [("id", completion_id)])
    if completion is None or completion.get("status") != "approved":
        return d._scalar_result("apply_completion_evaluation", False)

    achievement_id = d._as_int(completion.get("achievement_id"))
    if achievement_id is None:
        return d._scalar_result("apply_completion_evaluation", False)
    achievement = d._find_one(client, "achievements", [("id", achievement_id)])
    if achievement is None or achievement.get("status") != "published":
        return d._scalar_result("apply_completion_evaluation", False)

    user_id = str(completion.get("user_id") or "")
    if not user_id:
        return d._scalar_result("apply_completion_evaluation", False)

    evaluations = d._fetch_all(
        client, "evaluations", "id,achievement_id,user_id,position,locked"
    )
    user_evaluations = [
        row for row in evaluations if str(row.get("user_id")) == user_id
    ]
    if any(
        int(row.get("achievement_id") or 0) == achievement_id
        for row in user_evaluations
    ):
        return d._scalar_result("apply_completion_evaluation", False)

    harder_count = d._as_int(completion.get("requested_harder_count"))
    if harder_count is None:
        if user_evaluations:
            return d._scalar_result("apply_completion_evaluation", False)
        harder_count = 0

    position, existing = _place_in_scale(
        client,
        user_id=user_id,
        achievement_id=achievement_id,
        harder_count=harder_count,
        evaluations=evaluations,
    )
    _store_evaluation(
        client,
        achievement_id=achievement_id,
        user_id=user_id,
        position=position,
        existing=existing,
    )
    _refresh_achievement_stats(
        client,
        achievement_id=achievement_id,
        ranking_status=achievement.get("ranking_status"),
        actor_id=d._resolve_actor(client, params),
    )
    _recompute(client)
    return d._scalar_result("apply_completion_evaluation", True)
