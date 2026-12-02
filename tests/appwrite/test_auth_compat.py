"""Совместимость Auth-адаптера Appwrite с объектной формой supabase-py."""

from __future__ import annotations

from app.database.appwrite_compat import AppwriteCompatClient
from app.services import auth_appwrite

USER = {
    "id": "user-1",
    "user_id": "user-1",
    "email": "user@example.com",
    "user_metadata": {"username": "lucas"},
    "app_metadata": {"emailVerification": False},
}
SESSION = {
    "access_token": "session-secret",
    "refresh_token": "session-secret",
    "expires_in": 60,
}


def test_sign_in_returns_attribute_response(monkeypatch) -> None:
    monkeypatch.setattr(
        auth_appwrite,
        "sign_in_with_password",
        lambda email, password: {"user": USER, "session": SESSION},
    )

    result = AppwriteCompatClient().auth.sign_in_with_password(
        {"email": "user@example.com", "password": "secret"}
    )

    assert result.user.id == "user-1"
    assert result.user.email == "user@example.com"
    assert result.session.access_token == "session-secret"
    assert result.session.expires_in == 60


def test_get_user_and_refresh_return_user_response(monkeypatch) -> None:
    monkeypatch.setattr(auth_appwrite, "get_user", lambda token: USER)
    monkeypatch.setattr(
        auth_appwrite,
        "refresh_session",
        lambda token: {"user": USER, "session": {**SESSION, "access_token": "jwt"}},
    )

    client = AppwriteCompatClient()
    assert client.auth.get_user("session-secret").user.id == "user-1"
    refreshed = client.auth.refresh_session("session-secret")
    assert refreshed.session.access_token == "jwt"
    assert refreshed.user.user_metadata == {"username": "lucas"}


def test_admin_api_matches_lthub_expectations(monkeypatch) -> None:
    monkeypatch.setattr(auth_appwrite, "get_user_by_id", lambda uid: USER)
    monkeypatch.setattr(
        auth_appwrite,
        "list_users",
        lambda page, per_page: {"total": 1, "users": [USER]},
    )
    monkeypatch.setattr(
        auth_appwrite,
        "create_user",
        lambda email, password, metadata: USER,
    )
    monkeypatch.setattr(
        auth_appwrite,
        "update_user_by_id",
        lambda uid, fields: {**USER, "user_metadata": fields.get("user_metadata", {})},
    )

    client = AppwriteCompatClient()
    assert client.auth.admin.get_user_by_id("user-1").user.email == "user@example.com"
    users = client.auth.admin.list_users(page=1, per_page=1000)
    assert [user.id for user in users] == ["user-1"]
    created = client.auth.admin.create_user(
        {"email": "user@example.com", "password": "secret", "email_confirm": True}
    )
    assert created.user.id == "user-1"
    updated = client.auth.admin.update_user_by_id(
        "user-1", {"user_metadata": {"username": "new"}}
    )
    assert updated.user.user_metadata == {"username": "new"}
