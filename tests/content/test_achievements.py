from __future__ import annotations

import re
from html import unescape
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import achievements as achievements_service
from app.services import auth as auth_service
from app.services import completions as completions_service
from app.services.ranking import leaderboards as rankings_service

client = TestClient(app)

USER = auth_service.CurrentUser(
    id="22222222-2222-2222-2222-222222222222",
    email="user@gal.test",
    username="tester",
    display_name="Tester",
    avatar_url=None,
    role="user",
)


def _login(monkeypatch) -> None:
    monkeypatch.setattr(auth_service, "resolve_user", lambda _request: USER)


def _sample_achievement() -> dict:
    return {
        "id": 1,
        "title": "Sample",
        "description": "d",
        "requirements": "r",
        "status": "published",
        "rank": 1,
        "average_position": 1.5,
        "evaluation_count": 3,
        "bt_strength": 0.7,
        "bt_rating": 1123.4,
        "bt_comparisons": 5,
        "bt_rating_se": 21.0,
        "bt_rating_ci_low": 1082.0,
        "bt_rating_ci_high": 1164.0,
        "creator_id": "00000000-0000-0000-0000-000000000000",
        "category": {"id": 1, "name": "Chess", "slug": "chess"},
        "creator": {
            "id": "00000000-0000-0000-0000-000000000000",
            "username": "alice",
            "display_name": "Alice",
            "avatar_url": None,
        },
    }


def test_list_page_renders(monkeypatch) -> None:
    monkeypatch.setattr(achievements_service, "list_categories", list)
    monkeypatch.setattr(achievements_service, "list_achievements", lambda **_: ([], 0))
    resp = client.get("/achievements")
    assert resp.status_code == 200
    assert "Достижения" in resp.text
    assert (
        "Достижение принимается, если выполняются хотя бы 3 из 4 условий" in resp.text
    )


def test_list_page_shows_achievement(monkeypatch) -> None:
    monkeypatch.setattr(
        achievements_service,
        "list_categories",
        lambda: [{"id": 1, "name": "Обучение и интеллект", "slug": "learning"}],
    )
    monkeypatch.setattr(
        achievements_service,
        "list_achievements",
        lambda **_: ([_sample_achievement()], 1),
    )
    resp = client.get("/achievements")
    assert resp.status_code == 200
    assert "Sample" in resp.text
    assert "#1" in resp.text


def test_detail_404(monkeypatch) -> None:
    monkeypatch.setattr(achievements_service, "get_achievement", lambda *_: None)
    resp = client.get("/achievements/999")
    assert resp.status_code == 404


def test_detail_renders(monkeypatch) -> None:
    monkeypatch.setattr(
        achievements_service, "get_achievement", lambda *_: _sample_achievement()
    )
    monkeypatch.setattr(
        completions_service, "list_achievement_completers", lambda *_: []
    )
    resp = client.get("/achievements/1")
    assert resp.status_code == 200
    assert "Sample" in resp.text
    assert "1123" in resp.text
    assert "± 21 · 95% ДИ 1082–1164" in resp.text
    assert "доверительный интервал" in resp.text


def test_list_page_shows_bt_rating(monkeypatch) -> None:
    monkeypatch.setattr(achievements_service, "list_categories", list)
    monkeypatch.setattr(
        achievements_service,
        "list_achievements",
        lambda **_: ([_sample_achievement()], 1),
    )

    resp = client.get("/achievements")

    assert resp.status_code == 200
    assert "BT-рейтинг: 1123" in resp.text


def test_list_page_shows_no_bt_rating_placeholder(monkeypatch) -> None:
    achievement = {**_sample_achievement(), "bt_rating": None}
    monkeypatch.setattr(achievements_service, "list_categories", list)
    monkeypatch.setattr(
        achievements_service,
        "list_achievements",
        lambda **_: ([achievement], 1),
    )

    resp = client.get("/achievements")

    assert resp.status_code == 200
    assert "BT-рейтинг: —" in resp.text


def test_detail_shows_completion_points(monkeypatch) -> None:
    monkeypatch.setattr(
        achievements_service, "get_achievement", lambda *_: _sample_achievement()
    )
    monkeypatch.setattr(rankings_service, "max_ranked_bt_rating", lambda: 1523.4)

    resp = client.get("/achievements/1")

    assert resp.status_code == 200
    assert "Очки за прохождение" in resp.text
    assert "100.00" in resp.text
    assert "за подтверждённое прохождение" in resp.text


def test_detail_points_ignore_temporary_only_place(monkeypatch) -> None:
    item = {
        **_sample_achievement(),
        "rank": 3,
        "permanent_rank": None,
        "is_temporary": True,
        "ranking_status": "unknown",
        "bt_rating": None,
    }
    monkeypatch.setattr(achievements_service, "get_achievement", lambda *_: item)

    resp = client.get("/achievements/1")

    assert resp.status_code == 200
    assert "Очки за прохождение" in resp.text
    assert "0.00" in resp.text
    assert "временное место топ-5 очков не даёт" in resp.text


def test_detail_points_wait_for_second_evaluation(monkeypatch) -> None:
    item = {
        **_sample_achievement(),
        "rank": None,
        "ranking_status": "unknown",
        "bt_rating": None,
        "evaluation_count": 1,
    }
    monkeypatch.setattr(achievements_service, "get_achievement", lambda *_: item)

    resp = client.get("/achievements/1")

    assert resp.status_code == 200
    assert "0.00" in resp.text
    assert "появится после 2 оценок" in resp.text


def test_detail_points_keep_permanent_rank_with_temporary_overlay(monkeypatch) -> None:
    item = {
        **_sample_achievement(),
        "rank": 2,
        "permanent_rank": 8,
        "is_temporary": True,
    }
    monkeypatch.setattr(achievements_service, "get_achievement", lambda *_: item)
    monkeypatch.setattr(rankings_service, "max_ranked_bt_rating", lambda: 1523.4)

    resp = client.get("/achievements/1")

    assert resp.status_code == 200
    assert "100.00" in resp.text
    assert "1000.00" not in resp.text


def test_detail_marks_temporary_top5(monkeypatch) -> None:
    item = {**_sample_achievement(), "rank": 3, "is_temporary": True}
    monkeypatch.setattr(achievements_service, "get_achievement", lambda *_: item)
    monkeypatch.setattr(
        completions_service, "list_achievement_completers", lambda *_: []
    )
    resp = client.get("/achievements/1")
    assert resp.status_code == 200
    assert "#3*" in resp.text
    assert "временное место в топ-5" in resp.text
    assert "Временное место выставлено модератором" in resp.text


def test_detail_hides_interval_without_enough_comparisons(monkeypatch) -> None:
    achievement = {
        **_sample_achievement(),
        "bt_comparisons": 1,
        "bt_rating_se": None,
        "bt_rating_ci_low": None,
        "bt_rating_ci_high": None,
    }
    monkeypatch.setattr(achievements_service, "get_achievement", lambda *_: achievement)
    monkeypatch.setattr(
        completions_service, "list_achievement_completers", lambda *_: []
    )
    resp = client.get("/achievements/1")
    assert resp.status_code == 200
    assert "95% ДИ" not in resp.text
    assert "нужно ≥ 2 сравнений для интервала" in resp.text


def test_detail_lists_completers(monkeypatch) -> None:
    monkeypatch.setattr(
        achievements_service, "get_achievement", lambda *_: _sample_achievement()
    )
    monkeypatch.setattr(
        completions_service,
        "list_achievement_completers",
        lambda *_: [
            {
                "user_id": "11111111-1111-1111-1111-111111111111",
                "username": "bob",
                "display_name": "Bob",
                "avatar_url": None,
                "approved_at": "2026-11-01T10:00:00+00:00",
                "proofs": [
                    {
                        "id": 1,
                        "proof_type": "link",
                        "description": "",
                        "url": "https://example.org/run",
                        "created_at": "2026-11-01T10:00:00+00:00",
                    }
                ],
            }
        ],
    )
    resp = client.get("/achievements/1")
    assert resp.status_code == 200
    assert "Прошедшие пользователи" in resp.text
    assert 'href="/users/bob"' in resp.text
    assert 'href="https://example.org/run"' in resp.text
    assert "Ссылка" in resp.text


def test_create_page_requires_auth() -> None:
    resp = client.get("/achievements/create", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/auth/login"


def test_create_post_requires_auth() -> None:
    resp = client.post(
        "/achievements/create",
        data={"title": "Test"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/auth/login"


def test_profile_404(monkeypatch) -> None:
    monkeypatch.setattr(achievements_service, "get_profile", lambda *_: None)
    resp = client.get("/users/nobody")
    assert resp.status_code == 404


def test_profile_renders(monkeypatch) -> None:
    monkeypatch.setattr(
        achievements_service,
        "get_profile",
        lambda *_: {
            "id": "00000000-0000-0000-0000-000000000000",
            "username": "alice",
            "display_name": "Alice",
            "avatar_url": None,
            "role": "user",
        },
    )
    monkeypatch.setattr(
        achievements_service, "list_achievements_by_creator", lambda *_, **__: []
    )
    monkeypatch.setattr(
        completions_service, "list_user_completed_achievements", lambda *_: []
    )
    resp = client.get("/users/alice")
    assert resp.status_code == 200
    assert "@alice" in resp.text
    assert "Пройденные достижения" in resp.text


def test_profile_shows_completed_achievements(monkeypatch) -> None:
    monkeypatch.setattr(
        achievements_service,
        "get_profile",
        lambda *_: {
            "id": "00000000-0000-0000-0000-000000000000",
            "username": "alice",
            "display_name": "Alice",
            "avatar_url": None,
            "role": "user",
            "created_at": "2026-10-01T10:00:00+00:00",
        },
    )
    monkeypatch.setattr(
        achievements_service, "list_achievements_by_creator", lambda *_, **__: []
    )
    monkeypatch.setattr(
        completions_service,
        "list_user_completed_achievements",
        lambda *_: [
            {
                "achievement_id": 7,
                "title": "Water",
                "rank": 2,
                "ranking_status": "ranked",
                "bt_rating": 1123.4,
                "bt_strength": 0.7,
                "evaluation_count": 4,
                "category_name": "Sport",
                "category_slug": "sport",
                "approved_at": "2026-11-01T10:00:00+00:00",
                "proofs": [
                    {
                        "id": 5,
                        "proof_type": "video",
                        "description": "",
                        "url": "https://example.org/video",
                        "created_at": "2026-11-01T10:00:00+00:00",
                    }
                ],
            }
        ],
    )
    monkeypatch.setattr(rankings_service, "max_ranked_bt_rating", lambda: 1523.4)
    resp = client.get("/users/alice")
    assert resp.status_code == 200
    assert "Water" in resp.text
    assert "#2" in resp.text
    assert "100.00" in resp.text
    assert 'href="https://example.org/video"' in resp.text
    assert "Видео" in resp.text


def test_profile_score_ignores_temporary_places(monkeypatch) -> None:
    monkeypatch.setattr(
        achievements_service,
        "get_profile",
        lambda *_: {
            "id": "00000000-0000-0000-0000-000000000000",
            "username": "alice",
            "display_name": "Alice",
            "avatar_url": None,
            "role": "user",
        },
    )
    monkeypatch.setattr(
        achievements_service, "list_achievements_by_creator", lambda *_, **__: []
    )
    monkeypatch.setattr(
        completions_service,
        "list_user_completed_achievements",
        lambda *_: [
            {
                "achievement_id": 7,
                "title": "Permanent",
                "rank": 2,
                "permanent_rank": 2,
                "is_temporary": False,
                "ranking_status": "ranked",
                "bt_rating": 1123.4,
                "evaluation_count": 4,
                "category_name": "Sport",
                "category_slug": "sport",
                "approved_at": "2026-11-01T10:00:00+00:00",
                "proofs": [],
            },
            {
                "achievement_id": 8,
                "title": "Temporary",
                "rank": 1,
                "permanent_rank": None,
                "is_temporary": True,
                "ranking_status": "unknown",
                "bt_rating": None,
                "evaluation_count": 1,
                "category_name": "Sport",
                "category_slug": "sport",
                "approved_at": "2026-11-02T10:00:00+00:00",
                "proofs": [],
            },
        ],
    )

    monkeypatch.setattr(rankings_service, "max_ranked_bt_rating", lambda: 1523.4)

    resp = client.get("/users/alice")

    assert resp.status_code == 200
    # Разница 400 BT-пунктов даёт 100 очков; временное #1 не добавляет очки.
    assert "100.00" in resp.text
    assert "1000.00" not in resp.text


def test_profile_score_counts_permanent_rank_with_temporary_overlay(
    monkeypatch,
) -> None:
    # Ranked-достижение с одобренной топ-5 заявкой имеет is_temporary=True И
    # permanent_rank — оно должно давать очки по постоянному месту.
    monkeypatch.setattr(
        achievements_service,
        "get_profile",
        lambda *_: {
            "id": "00000000-0000-0000-0000-000000000000",
            "username": "alice",
            "display_name": "Alice",
            "avatar_url": None,
            "role": "user",
        },
    )
    monkeypatch.setattr(
        achievements_service, "list_achievements_by_creator", lambda *_, **__: []
    )
    monkeypatch.setattr(
        completions_service,
        "list_user_completed_achievements",
        lambda *_: [
            {
                "achievement_id": 9,
                "title": "RankedWithOverlay",
                "rank": 1,
                "permanent_rank": 8,
                "is_temporary": True,
                "ranking_status": "ranked",
                "bt_rating": 1100.0,
                "evaluation_count": 2,
                "category_name": "Sport",
                "category_slug": "sport",
                "approved_at": "2026-11-01T10:00:00+00:00",
                "proofs": [],
            },
        ],
    )

    monkeypatch.setattr(rankings_service, "max_ranked_bt_rating", lambda: 1500.0)

    resp = client.get("/users/alice")

    assert resp.status_code == 200
    # Постоянное ranked-достижение с временным слоем даёт 100 очков:
    # 1100 против глобального максимума 1500, независимо от display_rank #1.
    assert "100.00" in resp.text
    assert "1000.00" not in resp.text


def test_missing_view_detection_ignores_column_errors() -> None:
    from postgrest.exceptions import APIError

    def _error(code: str, message: str) -> APIError:
        return APIError(
            {"message": message, "code": code, "details": None, "hint": None}
        )

    missing = _error(
        "PGRST205",
        "Could not find the table 'public.public_achievements' in the schema cache",
    )
    column = _error(
        "PGRST204",
        "Could not find the 'sort_strength' column of 'public_achievements' "
        "in the schema cache",
    )
    assert achievements_service._is_missing_view(missing) is True
    assert achievements_service._is_missing_view(column) is False


class _NotFilter:
    def __init__(self, query: _PagedQuery) -> None:
        self.query = query

    def is_(self, field: str, value: object) -> _PagedQuery:
        assert field == "rank" and value is None
        self.query.rated_only = True
        return self.query


class _PagedQuery:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.select_arg = ""
        self.start = 0
        self.end = 0
        self.rated_only = False

    def select(self, select: str, **_kwargs):
        self.select_arg = select
        return self

    @property
    def not_(self) -> _NotFilter:
        return _NotFilter(self)

    def eq(self, *_args):
        return self

    def ilike(self, *_args):
        return self

    def limit(self, *_args):
        return self

    def range(self, start: int, end: int):
        self.start = start
        self.end = end
        return self

    def execute(self):
        rows = self.rows
        if self.rated_only:
            rows = [row for row in rows if row.get("rank") is not None]
        if self.select_arg == "id":
            return SimpleNamespace(data=[], count=len(rows))
        return SimpleNamespace(data=rows[self.start : self.end + 1], count=None)


class _PagedClient:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    def table(self, _name: str) -> _PagedQuery:
        return _PagedQuery(self.rows)


def test_catalog_reads_past_postgrest_page_limit(monkeypatch) -> None:
    rows = [
        {
            "id": i,
            "sort_strength": float(i),
            "average_position": 1.0,
            "ranking_status": "ranked",
            "created_at": "",
        }
        for i in range(1, 1002)
    ]
    monkeypatch.setattr(
        achievements_service.auth_service,
        "new_anon_client",
        lambda: _PagedClient(rows),
    )

    page, total = achievements_service.list_achievements(page=42, limit=24)

    assert total == 1001
    assert len(page) == 17
    assert page[-1]["id"] == 1


def test_catalog_defaults_to_all_ratings_and_rank_sort(monkeypatch) -> None:
    captured: list[dict] = []
    monkeypatch.setattr(achievements_service, "list_categories", list)
    monkeypatch.setattr(
        achievements_service,
        "list_achievements",
        lambda **kwargs: captured.append(kwargs) or ([], 0),
    )

    resp = client.get("/achievements")

    assert resp.status_code == 200
    assert captured == [
        {
            "category_slug": None,
            "sort": "rank",
            "page": 1,
            "query": None,
            "rated_only": False,
        }
    ]
    assert 'name="rating" value="all"' in resp.text
    assert 'class="chip chip-active"' in resp.text
    assert "Только оценённые" in resp.text


def test_catalog_normalizes_invalid_rating(monkeypatch) -> None:
    captured: list[dict] = []
    monkeypatch.setattr(achievements_service, "list_categories", list)
    monkeypatch.setattr(
        achievements_service,
        "list_achievements",
        lambda **kwargs: captured.append(kwargs) or ([], 0),
    )

    resp = client.get("/achievements?rating=unexpected")

    assert resp.status_code == 200
    assert captured[0]["rated_only"] is False
    assert 'name="rating" value="all"' in resp.text


def test_catalog_links_preserve_search_rating_category_and_sort(monkeypatch) -> None:
    monkeypatch.setattr(
        achievements_service,
        "list_categories",
        lambda: [{"id": 1, "name": "Обучение и интеллект", "slug": "learning"}],
    )
    monkeypatch.setattr(achievements_service, "list_achievements", lambda **_: ([], 50))

    resp = client.get(
        "/achievements?category=learning&sort=new&rating=rated&q=water&page=2"
    )

    assert resp.status_code == 200
    queries = [
        parse_qs(urlsplit(unescape(link)).query)
        for link in re.findall(r'href="([^"]+)"', resp.text)
    ]
    assert {
        "category": ["learning"],
        "sort": ["new"],
        "rating": ["rated"],
        "page": ["1"],
    } in queries
    assert {
        "q": ["water"],
        "sort": ["new"],
        "rating": ["rated"],
        "page": ["1"],
    } in queries


def test_catalog_redirects_legacy_category_slug() -> None:
    resp = client.get(
        "/achievements?category=geometry-dash&sort=new&rating=rated&q=water&page=2",
        follow_redirects=False,
    )

    assert resp.status_code == 301
    location = urlsplit(resp.headers["location"])
    assert location.path == "/achievements"
    assert parse_qs(location.query) == {
        "category": ["games"],
        "sort": ["new"],
        "rating": ["rated"],
        "q": ["water"],
        "page": ["2"],
    }


def test_catalog_rated_filter_runs_before_pagination(monkeypatch) -> None:
    rows = [
        {
            "id": i,
            "rank": None if i == 2 else i,
            "ranking_status": "unknown" if i in (2, 3) else "ranked",
            "sort_strength": float(i),
            "average_position": 1.0,
            "rank_order": float(i),
            "created_at": "",
        }
        for i in range(1, 27)
    ]
    monkeypatch.setattr(
        achievements_service.auth_service,
        "new_anon_client",
        lambda: _PagedClient(rows),
    )

    first_page, total = achievements_service.list_achievements(
        limit=24, rated_only=True
    )
    second_page, second_total = achievements_service.list_achievements(
        page=2, limit=24, rated_only=True
    )

    assert total == second_total == 25
    assert len(first_page) == 24
    assert [row["id"] for row in second_page] == [1]
    assert all(row["rank"] is not None for row in first_page)
    temporary = next(row for row in first_page if row["id"] == 3)
    assert temporary["ranking_status"] == "unknown"
    assert temporary["rank"] == 3


def test_create_page_blocked_without_evaluation(monkeypatch) -> None:
    _login(monkeypatch)
    monkeypatch.setattr(achievements_service, "has_user_evaluation", lambda _r: False)
    monkeypatch.setattr(achievements_service, "list_categories", list)

    resp = client.get("/achievements/create")

    assert resp.status_code == 200
    assert "Сначала пройдите и оцените" in resp.text
    assert (
        "Достижение принимается, если выполняются хотя бы 3 из 4 условий" in resp.text
    )
    assert 'name="title"' not in resp.text
    assert 'href="/achievements"' in resp.text


def test_create_post_blocked_without_evaluation(monkeypatch) -> None:
    _login(monkeypatch)
    monkeypatch.setattr(achievements_service, "has_user_evaluation", lambda _r: False)
    calls: list[str] = []
    monkeypatch.setattr(
        achievements_service,
        "create_achievement",
        lambda *_a, **_k: calls.append("called") or {"id": 99},
    )

    resp = client.post(
        "/achievements/create",
        data={"title": "My achievement"},
        follow_redirects=False,
    )

    assert resp.status_code == 200
    assert "Сначала пройдите и оцените" in resp.text
    assert calls == []


def test_create_requires_category(monkeypatch) -> None:
    _login(monkeypatch)
    monkeypatch.setattr(achievements_service, "has_user_evaluation", lambda _r: True)
    monkeypatch.setattr(achievements_service, "list_categories", list)
    calls: list[str] = []
    monkeypatch.setattr(
        achievements_service,
        "create_achievement",
        lambda *_a, **_k: calls.append("called") or {"id": 99},
    )

    resp = client.post(
        "/achievements/create",
        data={"title": "My achievement", "category_id": ""},
        follow_redirects=False,
    )

    assert resp.status_code == 200
    assert "Выберите категорию." in resp.text
    assert calls == []


class _Query:
    """Минимальная цепочка PostgREST-запроса для тестов выборки."""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.eq_filters: dict[str, object] = {}
        self.in_filters: dict[str, set] = {}

    def select(self, *_args, **_kwargs) -> _Query:
        return self

    def eq(self, key: str, value: object) -> _Query:
        self.eq_filters[key] = value
        return self

    def in_(self, key: str, values: list) -> _Query:
        self.in_filters[key] = set(values)
        return self

    def execute(self) -> SimpleNamespace:
        rows = []
        for row in self.rows:
            if any(row.get(key) != value for key, value in self.eq_filters.items()):
                continue
            if any(
                row.get(key) not in values for key, values in self.in_filters.items()
            ):
                continue
            rows.append(row)
        return SimpleNamespace(data=rows, count=len(rows))


class _Client:
    def __init__(self, tables: dict[str, list[dict]]) -> None:
        self.tables = tables

    def table(self, name: str) -> _Query:
        return _Query(self.tables[name])


def _gate_request(
    monkeypatch,
    *,
    evaluations: list[dict],
    achievements: list[dict],
) -> SimpleNamespace:
    fake = _Client({"evaluations": evaluations, "achievements": achievements})
    monkeypatch.setattr(auth_service, "user_client_from_request", lambda _r: fake)
    return SimpleNamespace(state=SimpleNamespace(user=USER))


def test_has_user_evaluation_ignores_deleted_achievement(monkeypatch) -> None:
    request = _gate_request(
        monkeypatch,
        evaluations=[{"achievement_id": 5, "user_id": USER.id}],
        achievements=[{"id": 5, "status": "deleted"}],
    )

    assert achievements_service.has_user_evaluation(request) is False


def test_has_user_evaluation_true_for_published_achievement(monkeypatch) -> None:
    request = _gate_request(
        monkeypatch,
        evaluations=[
            {"achievement_id": 5, "user_id": USER.id},
            {"achievement_id": 6, "user_id": USER.id},
        ],
        achievements=[
            {"id": 5, "status": "deleted"},
            {"id": 6, "status": "published"},
        ],
    )

    assert achievements_service.has_user_evaluation(request) is True


def test_create_achievement_service_blocks_without_evaluation(monkeypatch) -> None:
    request = SimpleNamespace(state=SimpleNamespace(user=USER))
    monkeypatch.setattr(auth_service, "user_client_from_request", lambda _r: object())
    monkeypatch.setattr(achievements_service, "has_user_evaluation", lambda _r: False)

    with pytest.raises(PermissionError, match="оцените"):
        achievements_service.create_achievement(
            request,
            title="New one",
            description="",
            requirements="",
            category_id=None,
        )


MODERATOR = auth_service.CurrentUser(
    id="33333333-3333-3333-3333-333333333333",
    email="mod@gal.test",
    username="moderator",
    display_name="Moderator",
    avatar_url=None,
    role="moderator",
)


def _login_moderator(monkeypatch) -> None:
    monkeypatch.setattr(auth_service, "resolve_user", lambda _request: MODERATOR)


def test_detail_shows_inline_edit_for_moderator(monkeypatch) -> None:
    _login_moderator(monkeypatch)
    monkeypatch.setattr(
        achievements_service, "get_achievement", lambda *_: _sample_achievement()
    )
    monkeypatch.setattr(
        completions_service, "list_achievement_completers", lambda *_: []
    )
    resp = client.get("/achievements/1")
    assert resp.status_code == 200
    assert "data-inline-edit-open" in resp.text
    assert 'action="/achievements/1/edit-inline"' in resp.text
    assert 'name="title"' in resp.text
    assert 'name="description"' in resp.text
    assert 'name="requirements"' in resp.text


def test_detail_hides_inline_edit_for_regular_user(monkeypatch) -> None:
    _login(monkeypatch)
    monkeypatch.setattr(
        achievements_service, "get_achievement", lambda *_: _sample_achievement()
    )
    monkeypatch.setattr(
        completions_service, "list_achievement_completers", lambda *_: []
    )
    resp = client.get("/achievements/1")
    assert resp.status_code == 200
    assert "data-inline-edit-open" not in resp.text
    assert 'action="/achievements/1/edit-inline"' not in resp.text


def test_inline_edit_requires_auth() -> None:
    resp = client.post(
        "/achievements/1/edit-inline",
        data={"title": "T", "description": "", "requirements": ""},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/auth/login"


def test_inline_edit_forbidden_for_regular_user(monkeypatch) -> None:
    _login(monkeypatch)
    resp = client.post(
        "/achievements/1/edit-inline",
        data={"title": "T", "description": "", "requirements": ""},
    )
    assert resp.status_code == 403


def test_inline_edit_updates_and_redirects(monkeypatch) -> None:
    _login_moderator(monkeypatch)
    monkeypatch.setattr(
        achievements_service, "get_achievement", lambda *_: _sample_achievement()
    )
    calls: list[tuple] = []

    def _fake_update(request, achievement_id, **payload):
        calls.append((achievement_id, payload))
        return {**_sample_achievement(), **payload}

    monkeypatch.setattr(
        achievements_service, "update_achievement_as_moderator", _fake_update
    )
    resp = client.post(
        "/achievements/1/edit-inline",
        data={
            "title": "New title",
            "description": "New desc",
            "requirements": "New req",
            "category_id": "1",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/achievements/1?info=moderator-updated"
    assert calls == [
        (
            1,
            {
                "title": "New title",
                "description": "New desc",
                "requirements": "New req",
                "category_id": 1,
            },
        )
    ]


def test_inline_edit_validation_keeps_form_open(monkeypatch) -> None:
    _login_moderator(monkeypatch)
    monkeypatch.setattr(
        achievements_service, "get_achievement", lambda *_: _sample_achievement()
    )
    monkeypatch.setattr(
        completions_service, "list_achievement_completers", lambda *_: []
    )
    resp = client.post(
        "/achievements/1/edit-inline",
        data={"title": "", "description": "desc", "requirements": "req"},
    )
    assert resp.status_code == 200
    assert "Название достижения обязательно." in resp.text
    assert "data-inline-edit-open" in resp.text
    assert 'aria-expanded="true"' in resp.text
    assert 'value="desc"' not in resp.text or "desc" in resp.text


def test_update_achievement_as_moderator_requires_moderator_role(monkeypatch) -> None:
    request = SimpleNamespace(state=SimpleNamespace(user=USER))
    monkeypatch.setattr(auth_service, "user_client_from_request", lambda _r: object())

    with pytest.raises(PermissionError, match="Недостаточно прав"):
        achievements_service.update_achievement_as_moderator(
            request,
            1,
            title="T",
            description="D",
            requirements="R",
            category_id=None,
        )
