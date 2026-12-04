from fastapi.testclient import TestClient

import app.routers.appwrite_migration as migration_router
from app.config import Settings
from app.main import app
from app.services import auth as auth_service
from app.services import auth_appwrite

client = TestClient(app)


def _appwrite_auth(monkeypatch) -> None:
    monkeypatch.setattr(
        migration_router,
        "get_settings",
        lambda: Settings(auth_backend="appwrite"),
    )


def test_reset_password_page_ok(monkeypatch) -> None:
    _appwrite_auth(monkeypatch)
    resp = client.get("/auth/reset-password")
    assert resp.status_code == 200
    assert 'action="/auth/reset-password"' in resp.text
    assert 'name="username"' in resp.text
    assert 'name="password"' in resp.text
    assert 'name="password2"' in resp.text


def test_index_links_to_reset_password_page() -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'href="/auth/reset-password"' in resp.text


def test_reset_password_unknown_user(monkeypatch) -> None:
    _appwrite_auth(monkeypatch)
    monkeypatch.setattr(auth_service, "resolve_login_account", lambda _value: None)
    resp = client.post(
        "/auth/reset-password",
        data={"username": "nobody", "password": "secret123", "password2": "secret123"},
    )
    assert resp.status_code == 200
    assert "не найден" in resp.text


def test_reset_password_rejects_existing_password(monkeypatch) -> None:
    _appwrite_auth(monkeypatch)
    monkeypatch.setattr(
        auth_service,
        "resolve_login_account",
        lambda _value: ("uid-1", "user@example.com"),
    )
    monkeypatch.setattr(auth_appwrite, "has_password", lambda _uid: True)

    updates: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        auth_appwrite,
        "update_user_by_id",
        lambda uid, fields: updates.append((uid, fields)),
    )

    resp = client.post(
        "/auth/reset-password",
        data={"username": "alice", "password": "secret123", "password2": "secret123"},
    )
    assert resp.status_code == 200
    assert "Пароль уже установлен" in resp.text
    assert updates == []


def test_reset_password_sets_password(monkeypatch) -> None:
    _appwrite_auth(monkeypatch)
    monkeypatch.setattr(
        auth_service,
        "resolve_login_account",
        lambda _value: ("uid-1", "user@example.com"),
    )
    monkeypatch.setattr(auth_appwrite, "has_password", lambda _uid: False)

    updates: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        auth_appwrite,
        "update_user_by_id",
        lambda uid, fields: updates.append((uid, fields)),
    )

    resp = client.post(
        "/auth/reset-password",
        data={"username": "alice", "password": "secret123", "password2": "secret123"},
    )
    assert resp.status_code == 200
    assert "Пароль сохранён" in resp.text
    assert updates == [("uid-1", {"password": "secret123"})]


def test_reset_password_requires_matching_passwords(monkeypatch) -> None:
    _appwrite_auth(monkeypatch)

    def _unexpected(_value):
        raise AssertionError("lookup must not run when passwords differ")

    monkeypatch.setattr(auth_service, "resolve_login_account", _unexpected)
    resp = client.post(
        "/auth/reset-password",
        data={"username": "alice", "password": "secret123", "password2": "other123"},
    )
    assert resp.status_code == 200
    assert "не совпадают" in resp.text
