"""RPC рейтингов: пересчёт рангов, BT и лидерборд игроков."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.database.results import ExecResult
from app.services.ranking.core import (
    RankCandidate,
    compute_ranks,
    eligible_for_ranking,
    player_score,
)
from app.services.rpc import runtime as d


def recompute_ranks(client, params: Mapping[str, Any]) -> ExecResult:
    rows = d._fetch_all(client, "achievements")
    candidates: list[RankCandidate] = eligible_for_ranking(rows)
    ranks = compute_ranks(candidates)
    updated = 0
    for row in rows:
        achievement_id = d._as_int(row.get("id"))
        new_rank = ranks.get(achievement_id)
        if achievement_id is None or new_rank is None:
            continue
        if d._as_int(row.get("rank")) != new_rank:
            d._update_row(
                client, "achievements", "id", achievement_id, {"rank": new_rank}
            )
            updated += 1
    return d._scalar_result("recompute_ranks", updated)


def apply_bt_ratings(client, params: Mapping[str, Any]) -> ExecResult:
    d._require_service_role(client)
    ratings = params.get("p_ratings") or []
    if isinstance(ratings, str):
        import json

        ratings = json.loads(ratings)
    if not isinstance(ratings, list):
        d._fail("INVALID_RATINGS", "22023")
    updated: list[dict] = []
    allowed = {
        "strength",
        "rating",
        "comparisons",
        "updated_at",
        "rating_se",
        "rating_ci_low",
        "rating_ci_high",
    }
    for item in ratings:
        if not isinstance(item, Mapping):
            continue
        achievement_id = d._as_int(item.get("achievement_id"))
        if achievement_id is None:
            continue
        payload = {
            f"bt_{key}": value
            for key, value in item.items()
            if key in allowed and value is not None
        }
        if "rating" in payload:
            payload["bt_rating"] = payload.pop("rating")
        updated.extend(
            d._update_row(client, "achievements", "id", achievement_id, payload)
        )
    return ExecResult(updated)


def _eligible_achievements(client) -> tuple[dict[str, dict], float | None]:
    """Достижения, участвующие в очках, и лучший BT-рейтинг."""
    eligible: dict[str, dict] = {}
    for row in d._fetch_all(client, "achievements"):
        if row.get("status") != "published":
            continue
        if row.get("ranking_status") != "ranked":
            continue
        if row.get("rank") is None or row.get("bt_rating") is None:
            continue
        eligible[str(row.get("id"))] = row
    maximum = (
        max(float(row["bt_rating"]) for row in eligible.values()) if eligible else None
    )
    return eligible, maximum


def _player_rows(client, query: str = "") -> list[dict]:
    eligible, maximum = _eligible_achievements(client)
    profiles = {str(row.get("id")): row for row in d._fetch_all(client, "profiles")}
    totals: dict[str, dict[str, Any]] = {}
    needle = query.casefold().strip()
    for completion in d._fetch_all(client, "achievement_completions"):
        if completion.get("status") != "approved":
            continue
        achievement = eligible.get(str(completion.get("achievement_id")))
        if achievement is None:
            continue
        user_id = str(completion.get("user_id") or "")
        profile = profiles.get(user_id)
        if profile is None:
            continue
        if (
            needle
            and needle
            not in f"{profile.get('username', '')} {profile.get('display_name', '')}".casefold()
        ):
            continue
        score = player_score(
            d._as_float(achievement.get("bt_rating")),
            maximum,
        )
        entry = totals.setdefault(
            user_id,
            {
                "user_id": user_id,
                "username": profile.get("username") or "",
                "display_name": profile.get("display_name") or "",
                "achievement_count": 0,
                "score": 0.0,
            },
        )
        entry["achievement_count"] += 1
        entry["score"] = round(entry["score"] + score, 2)
    rows = sorted(
        totals.values(), key=lambda row: (-row["score"], row["username"].casefold())
    )
    total = len(rows)
    for row in rows:
        row["total_count"] = total
    return rows


def player_leaderboard(client, params: Mapping[str, Any]) -> ExecResult:
    return ExecResult(_player_rows(client))


def player_leaderboard_page(client, params: Mapping[str, Any]) -> ExecResult:
    rows = _player_rows(client)
    limit = max(d._as_int(params.get("p_limit"), 25) or 25, 1)
    offset = max(d._as_int(params.get("p_offset"), 0) or 0, 0)
    return ExecResult(rows[offset : offset + limit])


def player_leaderboard_search_page(client, params: Mapping[str, Any]) -> ExecResult:
    rows = _player_rows(client, str(params.get("p_query") or ""))
    limit = min(max(d._as_int(params.get("p_limit"), 25) or 25, 1), 100)
    offset = max(d._as_int(params.get("p_offset"), 0) or 0, 0)
    return ExecResult(rows[offset : offset + limit])
