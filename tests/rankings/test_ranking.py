from app.services.ranking.core import (
    RankCandidate,
    completion_points,
    compute_ranks,
    earns_points,
    eligible_for_ranking,
    player_score,
)


def _row(
    aid: int,
    avg: float | None = 1.0,
    rank_order: float = 0.0,
    status: str = "published",
    ranking: str = "ranked",
) -> dict:
    return {
        "id": aid,
        "status": status,
        "ranking_status": ranking,
        "average_position": avg,
        "rank_order": rank_order,
    }


# --- compute_ranks -----------------------------------------------------------


def test_compute_ranks_descending_difficulty() -> None:
    candidates = [
        RankCandidate(id=1, average_position=2.5),
        RankCandidate(id=2, average_position=1.0),
        RankCandidate(id=3, average_position=1.5),
    ]
    assert compute_ranks(candidates) == {2: 1, 3: 2, 1: 3}


def test_compute_ranks_ties_broken_by_rank_order() -> None:
    candidates = [
        RankCandidate(id=1, average_position=1.0, rank_order=0.5),
        RankCandidate(id=2, average_position=1.0, rank_order=0.1),
    ]
    assert compute_ranks(candidates) == {2: 1, 1: 2}


def test_compute_ranks_ties_broken_by_id() -> None:
    candidates = [
        RankCandidate(id=3, average_position=1.0, rank_order=0.0),
        RankCandidate(id=2, average_position=1.0, rank_order=0.0),
    ]
    assert compute_ranks(candidates) == {2: 1, 3: 2}


def test_compute_ranks_empty() -> None:
    assert compute_ranks([]) == {}


def test_compute_ranks_single() -> None:
    assert compute_ranks([RankCandidate(id=7, average_position=3.0)]) == {7: 1}


def test_compute_ranks_bit_strength_wins_over_average() -> None:
    candidates = [
        RankCandidate(id=1, average_position=1.0, bt_strength=-0.5),
        RankCandidate(id=2, average_position=3.0, bt_strength=1.5),
    ]
    assert compute_ranks(candidates) == {2: 1, 1: 2}


def test_compute_ranks_bt_none_falls_back_to_average() -> None:
    candidates = [
        RankCandidate(id=1, average_position=2.0),
        RankCandidate(id=2, average_position=1.0, bt_strength=0.2),
    ]
    assert compute_ranks(candidates) == {2: 1, 1: 2}


# --- eligible_for_ranking ----------------------------------------------------


def test_eligible_filters_non_published() -> None:
    rows = [_row(1, status="pending"), _row(2, status="rejected"), _row(3)]
    assert [c.id for c in eligible_for_ranking(rows)] == [3]


def test_eligible_filters_non_ranked() -> None:
    rows = [_row(1, ranking="unknown"), _row(2)]
    assert [c.id for c in eligible_for_ranking(rows)] == [2]


def test_eligible_skips_missing_position() -> None:
    rows = [_row(1, avg=None), _row(2)]
    assert [c.id for c in eligible_for_ranking(rows)] == [2]


def test_eligible_keeps_order_and_fields() -> None:
    rows = [_row(1, avg=2.0, rank_order=0.9), _row(2, avg=1.0, rank_order=0.1)]
    got = eligible_for_ranking(rows)
    assert got[0] == RankCandidate(id=1, average_position=2.0, rank_order=0.9)
    assert got[1] == RankCandidate(id=2, average_position=1.0, rank_order=0.1)


# --- player_score ------------------------------------------------------------


def test_player_score_max_rating_gives_1000() -> None:
    assert player_score(1280.0, 1280.0) == 1000.0


def test_player_score_400_rating_gap_gives_100() -> None:
    assert player_score(880.0, 1280.0) == 100.0


def test_player_score_800_rating_gap_gives_10() -> None:
    assert player_score(480.0, 1280.0) == 10.0


def test_player_score_rounds_to_two_decimals() -> None:
    assert player_score(1273.0, 1280.0) == 960.51


def test_player_score_missing_rating_or_max_is_zero() -> None:
    assert player_score(None, 1280.0) == 0.0
    assert player_score(1280.0, None) == 0.0
    assert player_score(None, None) == 0.0


def test_player_score_accepts_zero_and_negative_ratings() -> None:
    assert player_score(0.0, 400.0) == 100.0
    assert player_score(-400.0, 1000.0) == 0.32


# --- completion_points -------------------------------------------------------


def test_completion_points_uses_permanent_ranked_rating() -> None:
    row = {
        "status": "published",
        "ranking_status": "ranked",
        "rank": 2,
        "bt_rating": 1123.4,
    }

    assert completion_points(row, 1523.4) == 100.0


def test_completion_points_keep_ranked_overlay_but_skip_temporary_only() -> None:
    ranked = {
        "status": "published",
        "ranking_status": "ranked",
        "rank": 1,
        "permanent_rank": 8,
        "is_temporary": True,
        "bt_rating": 1123.4,
    }
    temporary = {
        "status": "published",
        "ranking_status": "unknown",
        "rank": 1,
        "permanent_rank": None,
        "is_temporary": True,
        "bt_rating": 1300.0,
    }

    assert earns_points(ranked) is True
    assert completion_points(ranked, 1523.4) == 100.0
    assert earns_points(temporary) is False
    assert completion_points(temporary, 1523.4) == 0.0


def test_completion_points_skip_unpublished_and_unranked() -> None:
    pending = {
        "status": "pending",
        "ranking_status": "ranked",
        "rank": 1,
        "bt_rating": 1300.0,
    }
    unknown = {
        "status": "published",
        "ranking_status": "unknown",
        "rank": None,
        "bt_rating": 1300.0,
    }

    assert completion_points(pending, 1300.0) == 0.0
    assert completion_points(unknown, 1300.0) == 0.0
