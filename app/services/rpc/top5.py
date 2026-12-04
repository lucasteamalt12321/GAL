"""RPC временного top-5 рейтинга.

Повторяет SQL-функцию ``apply_temporary_ratings`` (миграция 030) и
триггерную конвертацию заявок после третьей обычной оценки (027).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from app.database.results import ExecResult
from app.services.rpc import runtime as d

logger = logging.getLogger(__name__)

CONVERT_STATUSES = ("pending", "expert_review", "approved")
CONVERT_REASON = "Автоматическая конвертация после третьей оценки"


def record_event(
    client,
    application_id: int,
    actor_id: str | None,
    event_type: str,
    payload: Mapping[str, Any] | None = None,
) -> None:
    """Append-only журнал заявки (замена SQL-триггеров 027)."""
    d._insert_row(
        client,
        "top5_events",
        {
            "application_id": int(application_id),
            "actor_id": actor_id,
            "event_type": event_type,
            "payload": dict(payload or {}),
            "created_at": d._now_iso(),
        },
    )


def convert_claims_after_third(
    client, achievement_id: int, actor_id: str | None = None
) -> int:
    """Переводит живые заявки достижения в ``converted`` после 3-й оценки."""
    applications = [
        row
        for row in d._fetch_all(
            client, "top5_applications", "id,achievement_id,status,decision_reason"
        )
        if int(row.get("achievement_id") or 0) == achievement_id
    ]
    converted = 0
    for application in applications:
        previous = str(application.get("status") or "")
        if previous not in CONVERT_STATUSES:
            continue
        reason = str(application.get("decision_reason") or "").strip() or CONVERT_REASON
        d._update_row(
            client,
            "top5_applications",
            "id",
            application["id"],
            {
                "status": "converted",
                "converted_at": d._now_iso(),
                "decision_reason": reason,
            },
        )
        try:
            record_event(
                client,
                application["id"],
                actor_id,
                "status_changed",
                {"from": previous, "to": "converted", "reason": reason},
            )
        except Exception:
            logger.warning(
                "top5 conversion event for %s not recorded",
                application["id"],
                exc_info=True,
            )
        converted += 1
    return converted


def _eligible(client, achievement_id: int, application_id: Any) -> bool:
    """Повторяет eligibility из SQL 030: заявка approved, достижение в топ-5."""
    application = d._find_one(
        client, "top5_applications", [("id", d._as_int(application_id))]
    )
    if (
        application is None
        or application.get("status") != "approved"
        or d._as_int(application.get("achievement_id")) != achievement_id
    ):
        return False
    achievements = d._find_one(client, "achievements", [("id", achievement_id)])
    if achievements is None or achievements.get("status") != "published":
        return False
    if int(achievements.get("evaluation_count") or 0) >= 3:
        return False
    rank = d._as_int(achievements.get("rank"))
    return rank is None or rank > 5


def apply_temporary_ratings(client, params: Mapping[str, Any]) -> ExecResult:
    d._require_service_role(client)
    ratings = params.get("p_ratings") or []
    if isinstance(ratings, str):
        ratings = json.loads(ratings)
    if not isinstance(ratings, list):
        d._fail("INVALID_RATINGS", "22023")

    # Как SQL 030: удаляем только строки, потерявшие право на временный рейтинг.
    for existing in d._fetch_all(
        client,
        "achievement_temporary_ratings",
        "achievement_id,application_id",
    ):
        achievement_id = d._as_int(existing.get("achievement_id"))
        if achievement_id is None:
            continue
        if not _eligible(client, achievement_id, existing.get("application_id")):
            d._delete_where(
                client,
                "achievement_temporary_ratings",
                [("achievement_id", achievement_id)],
            )

    upserted = 0
    for item in ratings:
        if not isinstance(item, Mapping):
            continue
        achievement_id = d._as_int(item.get("achievement_id"))
        if achievement_id is None:
            continue
        if item.get("strength") is None or item.get("rating") is None:
            continue
        if not _eligible(client, achievement_id, item.get("application_id")):
            continue
        payload = {
            "achievement_id": achievement_id,
            "application_id": d._as_int(item.get("application_id")),
            "strength": item.get("strength"),
            "rating": item.get("rating"),
            "evaluator_count": item.get("evaluator_count") or 0,
            "ordinary_evaluation_count": item.get("ordinary_evaluation_count") or 0,
            "computed_at": d._now_iso(),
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
