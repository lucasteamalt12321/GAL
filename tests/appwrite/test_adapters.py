"""Адаптеры Appwrite Auth/Storage: только фейки, без сети и секретов."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import pytest
from appwrite.exception import AppwriteException
from appwrite.query import Query

from app.database import appwrite_compat
from app.services import auth_appwrite, storage_appwrite

# Имя хелпера в compat-слое мог измениться во время параллельной интеграции.
compat_file_id = (
    getattr(appwrite_compat, "file_id_for_path", None) or appwrite_compat._file_id
)

EMAIL = "user@example.com"
SHARED_PASSWORD = "12345678"
SECRET = "session-secret"
JWT = "header.payload.signature"

USER = {
    "$id": "user-123",
    "email": EMAIL,
    "phone": None,
    "prefs": {"username": "lucas", "display_name": "Лука"},
    "emailVerification": False,
    "$createdAt": "2026-01-01T00:00:00.000Z",
}
SESSION = {"$id": "session-1", "userId": "user-123", "secret": SECRET}


class FakeClient:
    """Минимум от SDK Client: заголовки и сеттеры сессии/JWT."""

    def __init__(self) -> None:
        self._global_headers = {"x-appwrite-key": "fake-key"}
        self.session_calls: list[str] = []
        self.jwt_calls: list[str] = []

    def set_session(self, value: str) -> FakeClient:
        self.session_calls.append(value)
        self._global_headers["x-appwrite-session"] = value
        return self

    def set_jwt(self, value: str) -> FakeClient:
        self.jwt_calls.append(value)
        self._global_headers["x-appwrite-jwt"] = value
        return self


class State:
    def __init__(self) -> None:
        self.client = FakeClient()
        self.accounts: list[FakeAccount] = []
        self.users: list[FakeUsers] = []
        self.storage_errors: dict[str, AppwriteException] = {}
        self.account_errors: dict[str, AppwriteException] = {}
        self.users_errors: dict[str, AppwriteException] = {}
        self.user_rows: list[dict[str, Any]] = [dict(USER)]
        self.user_total = 1
        self.session_rows: list[dict[str, Any]] = [
            {"$id": "session-1", "userId": "user-123"}
        ]
        self.conflict_once = False
        self.conflict_always = False


class FakeAccount:
    def __init__(self, client: FakeClient, state: State) -> None:
        self.client = client
        self.state = state
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        state.accounts.append(self)

    def _record(self, name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        self.calls.append((name, args, kwargs))
        error = self.state.account_errors.get(name)
        if error is not None:
            raise error

    def get(self) -> dict[str, Any]:
        self._record("get", (), {})
        return dict(USER)

    def create_email_password_session(
        self, email: str, password: str
    ) -> dict[str, Any]:
        self._record("create_email_password_session", (email, password), {})
        return dict(SESSION)

    def create(
        self, user_id: str, email: str, password: str, name: str | None = None
    ) -> dict[str, Any]:
        self._record("create", (user_id, email, password), {"name": name})
        return {**USER, "$id": user_id, "email": email}

    def create_jwt(self) -> dict[str, Any]:
        self._record("create_jwt", (), {})
        return {"jwt": "new-jwt-value"}

    def delete_sessions(self) -> dict[str, Any]:
        self._record("delete_sessions", (), {})
        return {}

    def create_recovery(self, email: str, url: str) -> dict[str, Any]:
        self._record("create_recovery", (email, url), {})
        return {}

    def update_password(self, password: str, old_password: str | None = None) -> dict:
        self._record("update_password", (password,), {})
        return dict(USER)


class FakeUsers:
    def __init__(self, client: FakeClient, state: State) -> None:
        self.client = client
        self.state = state
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        state.users.append(self)

    def _record(self, name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        self.calls.append((name, args, kwargs))
        error = self.state.users_errors.get(name)
        if error is not None:
            raise error

    def get(self, user_id: str) -> dict[str, Any]:
        self._record("get", (user_id,), {})
        return {**USER, "$id": user_id}

    def list(self, queries: list[str] | None = None, total: bool | None = None) -> dict:
        self._record("list", (), {"queries": queries, "total": total})
        params = {
            item["method"]: item["values"][0]
            for item in (json.loads(query) for query in (queries or []))
        }
        offset = int(params.get("offset", 0))
        limit = int(params.get("limit", 100))
        return {
            "users": [
                dict(item) for item in self.state.user_rows[offset : offset + limit]
            ],
            "total": self.state.user_total,
        }

    def create_jwt(
        self, user_id: str, session_id: str | None = None, duration: float | None = None
    ) -> dict[str, Any]:
        self._record(
            "create_jwt",
            (user_id,),
            {"session_id": session_id, "duration": duration},
        )
        return {"jwt": "new-jwt-value"}

    def list_sessions(self, user_id: str, total: bool | None = None) -> dict[str, Any]:
        self._record("list_sessions", (user_id,), {"total": total})
        return {
            "total": len(self.state.session_rows),
            "sessions": self.state.session_rows,
        }

    def create(
        self,
        user_id: str,
        email: str | None = None,
        phone: str | None = None,
        password: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        self._record(
            "create",
            (user_id,),
            {"email": email, "phone": phone, "password": password, "name": name},
        )
        return {**USER, "$id": user_id, "email": email or EMAIL}

    def update_prefs(self, user_id: str, prefs: dict[str, Any]) -> dict[str, Any]:
        self._record("update_prefs", (user_id,), {"prefs": prefs})
        return dict(prefs)

    def update_email(self, user_id: str, email: str) -> dict[str, Any]:
        self._record("update_email", (user_id, email), {})
        return dict(USER)

    def update_name(self, user_id: str, name: str) -> dict[str, Any]:
        self._record("update_name", (user_id, name), {})
        return dict(USER)

    def update_phone(self, user_id: str, number: str) -> dict[str, Any]:
        self._record("update_phone", (user_id, number), {})
        return dict(USER)

    def update_password(self, user_id: str, password: str) -> dict[str, Any]:
        self._record("update_password", (user_id, password), {})
        return dict(USER)

    def update_email_verification(self, user_id: str, value: bool) -> dict[str, Any]:
        self._record("update_email_verification", (user_id, value), {})
        return dict(USER)

    def update_phone_verification(self, user_id: str, value: bool) -> dict[str, Any]:
        self._record("update_phone_verification", (user_id, value), {})
        return dict(USER)

    def update_status(self, user_id: str, value: bool) -> dict[str, Any]:
        self._record("update_status", (user_id, value), {})
        return dict(USER)

    def update_labels(self, user_id: str, labels: list[str]) -> dict[str, Any]:
        self._record("update_labels", (user_id, labels), {})
        return dict(USER)


class FakeStorage:
    def __init__(self, state: State) -> None:
        self.state = state
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.files: dict[str, bytes] = {}
        self.types: dict[str, str | None] = {}

    def _fail(self, name: str) -> None:
        error = self.state.storage_errors.get(name)
        if error is not None:
            raise error

    def create_file(self, bucket: str, file_id: str, source: Any) -> dict[str, Any]:
        self.calls.append(("create_file", (bucket, file_id)))
        conflict = self.state.conflict_always or self.state.conflict_once
        if self.state.conflict_once:
            self.state.conflict_once = False
        if conflict:
            raise AppwriteException("file exists", code=409, type="file_already_exists")
        self.files[file_id] = source.data
        self.types[file_id] = source.mime_type
        return {
            "$id": file_id,
            "sizeOriginal": len(source.data),
            "mimeType": source.mime_type,
        }

    def delete_file(self, bucket: str, file_id: str) -> dict[str, Any]:
        self.calls.append(("delete_file", (bucket, file_id)))
        self._fail("delete_file")
        self.files.pop(file_id, None)
        return {}

    def get_file_download(
        self, bucket: str, file_id: str, token: str | None = None
    ) -> bytes:
        self.calls.append(("get_file_download", (bucket, file_id)))
        self._fail("get_file_download")
        if file_id not in self.files:
            raise AppwriteException("missing", code=404, type="file_not_found")
        return self.files[file_id]


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    state = State()

    def account_factory(client: FakeClient) -> FakeAccount:
        return FakeAccount(client, state)

    def users_factory(client: FakeClient) -> FakeUsers:
        return FakeUsers(client, state)

    storage = FakeStorage(state)
    monkeypatch.setattr(auth_appwrite, "get_appwrite_client", lambda: state.client)
    monkeypatch.setattr(auth_appwrite.ID, "unique", lambda: "generated-user-id")
    monkeypatch.setattr(auth_appwrite, "Account", account_factory)
    monkeypatch.setattr(auth_appwrite, "Users", users_factory)
    monkeypatch.setattr(storage_appwrite, "get_storage", lambda: storage)
    monkeypatch.setattr(storage_appwrite, "bucket_id", lambda: "proofs")
    return SimpleNamespace(state=state, storage=storage)


def test_get_user_shape_and_session_header(fakes: SimpleNamespace) -> None:
    result = auth_appwrite.get_user(SECRET)

    assert result == {
        "id": "user-123",
        "user_id": "user-123",
        "email": EMAIL,
        "phone": None,
        "app_metadata": {"emailVerification": False},
        "user_metadata": {"username": "lucas", "display_name": "Лука"},
        "created_at": "2026-01-01T00:00:00.000Z",
    }
    account = fakes.state.accounts[-1]
    assert account.calls == [("get", (), {})]
    assert account.client._global_headers["x-appwrite-session"] == SECRET
    assert fakes.state.client.session_calls == [SECRET]
    assert "x-appwrite-key" not in account.client._global_headers


def test_get_user_with_jwt_sets_jwt_header(fakes: SimpleNamespace) -> None:
    auth_appwrite.get_user(JWT)

    account = fakes.state.accounts[-1]
    assert account.client._global_headers["x-appwrite-jwt"] == JWT
    assert fakes.state.client.jwt_calls == [JWT]
    assert fakes.state.client.session_calls == [JWT]


def test_sign_in_returns_session_shape_and_passes_password(
    fakes: SimpleNamespace,
) -> None:
    result = auth_appwrite.sign_in_with_password(EMAIL, SHARED_PASSWORD)

    assert set(result) == {"user", "session"}
    assert result["user"]["id"] == "user-123"
    assert result["session"] == {
        "access_token": "new-jwt-value",
        "refresh_token": "user-123:session-1",
        "expires_in": auth_appwrite.JWT_TTL_SECONDS,
    }
    assert fakes.state.accounts[-1].calls == [
        ("create_email_password_session", (EMAIL, SHARED_PASSWORD), {}),
    ]
    assert (
        "create_jwt",
        ("user-123",),
        {"session_id": "session-1", "duration": None},
    ) in (fakes.state.users[-1].calls)


def test_shared_password_is_not_hardcoded() -> None:
    source = Path(auth_appwrite.__file__).read_text(encoding="utf-8")
    assert SHARED_PASSWORD not in source


def test_sign_up_creates_user_prefs_and_session(fakes: SimpleNamespace) -> None:
    result = auth_appwrite.sign_up(EMAIL, SHARED_PASSWORD, {"username": "lucas"})

    account = fakes.state.accounts[0]
    assert account.calls[0][0] == "create"
    assert account.calls[0][1][1:] == (EMAIL, SHARED_PASSWORD)
    assert fakes.state.users[0].calls[0] == (
        "update_prefs",
        ("generated-user-id",),
        {"prefs": {"username": "lucas"}},
    )
    assert result["session"]["access_token"] == "new-jwt-value"
    assert result["user"]["user_metadata"]["username"] == "lucas"


def test_refresh_session_renews_jwt_for_active_session(
    fakes: SimpleNamespace,
) -> None:
    refresh = "user-123:session-1"
    result = auth_appwrite.refresh_session(refresh)

    assert result["session"] == {
        "access_token": "new-jwt-value",
        "refresh_token": refresh,
        "expires_in": auth_appwrite.JWT_TTL_SECONDS,
    }
    assert result["user"]["id"] == "user-123"
    assert fakes.state.users[0].calls[0] == (
        "list_sessions",
        ("user-123",),
        {"total": None},
    )


def test_refresh_session_rejects_removed_session(fakes: SimpleNamespace) -> None:
    fakes.state.session_rows = []

    with pytest.raises(auth_appwrite.AppwriteAuthError) as excinfo:
        auth_appwrite.refresh_session("user-123:session-1")

    assert excinfo.value.code == "invalid_token"


def test_sign_out_recovery_and_password_update(fakes: SimpleNamespace) -> None:
    assert auth_appwrite.sign_out(SECRET) == {"signed_out": True}
    assert fakes.state.accounts[-1].calls == [("delete_sessions", (), {})]

    assert auth_appwrite.reset_password_for_email(EMAIL, "https://gal.test/reset") == {
        "sent": True,
        "email": EMAIL,
    }
    assert fakes.state.accounts[-1].calls == [
        ("create_recovery", (EMAIL, "https://gal.test/reset"), {})
    ]

    updated = auth_appwrite.update_password(SECRET, "new-password")
    assert updated["id"] == "user-123"
    assert fakes.state.accounts[-1].calls == [
        ("update_password", ("new-password",), {})
    ]


def test_admin_users_api_shapes_and_pagination(fakes: SimpleNamespace) -> None:
    assert auth_appwrite.get_user_by_id("user-123")["id"] == "user-123"

    listed = auth_appwrite.list_users(page=1, per_page=10)
    assert listed == {"total": 1, "users": [auth_appwrite.get_user_by_id("user-123")]}
    list_call = next(call for call in fakes.state.users[-2].calls if call[0] == "list")
    queries = list_call[2]["queries"]
    assert Query.offset(0) in queries
    assert Query.limit(10) in queries
    assert list_call[2]["total"] is None


def test_list_users_assembles_supabase_sized_pages(fakes: SimpleNamespace) -> None:
    fakes.state.user_rows = [{**USER, "$id": f"user-{index}"} for index in range(250)]
    fakes.state.user_total = 250

    listed = auth_appwrite.list_users(page=2, per_page=150)

    assert listed["total"] == 250
    assert [item["id"] for item in listed["users"]] == [
        f"user-{index}" for index in range(150, 250)
    ]
    list_calls = [call for call in fakes.state.users[-1].calls if call[0] == "list"]
    assert [call[2]["queries"] for call in list_calls] == [
        [Query.offset(100), Query.limit(100)],
        [Query.offset(200), Query.limit(100)],
    ]
    assert all(call[2]["total"] is None for call in list_calls)

    created = auth_appwrite.create_user(EMAIL, SHARED_PASSWORD, {"username": "new"})
    assert created["user_id"] == "generated-user-id"
    create_call = next(
        call for user in fakes.state.users for call in user.calls if call[0] == "create"
    )
    assert create_call[2]["password"] == SHARED_PASSWORD

    updated = auth_appwrite.update_user_by_id(
        "user-123", {"password": SHARED_PASSWORD, "prefs": {"username": "updated"}}
    )
    assert updated["id"] == "user-123"
    updater = fakes.state.users[-2]
    assert any(
        call[0] == "update_prefs" and call[2]["prefs"] == {"username": "updated"}
        for call in updater.calls
    )
    assert any(call[0] == "update_password" for call in updater.calls)
    with pytest.raises(auth_appwrite.AppwriteAuthValidationError):
        auth_appwrite.update_user_by_id("user-123", {"unknown_field": 1})


@pytest.mark.parametrize(
    ("error", "code", "status"),
    [
        (
            AppwriteException("bad", code=401, type="user_invalid_credentials"),
            "invalid_credentials",
            401,
        ),
        (
            AppwriteException(
                "slow down", code=429, type="general_rate_limit_exceeded"
            ),
            "over_request_rate_limit",
            429,
        ),
        (
            AppwriteException("missing", code=404, type="user_not_found"),
            "user_not_found",
            404,
        ),
        (
            AppwriteException("exists", code=409, type="user_email_exists"),
            "email_exists",
            409,
        ),
        (
            AppwriteException("down", code=503, type="general_unavailable"),
            "service_unavailable",
            503,
        ),
    ],
)
def test_auth_errors_have_code_and_status(
    fakes: SimpleNamespace, error: AppwriteException, code: str, status: int
) -> None:
    fakes.state.account_errors["get"] = error

    with pytest.raises(auth_appwrite.AppwriteAuthError) as caught:
        auth_appwrite.get_user(SECRET)

    assert caught.value.code == code
    assert caught.value.status == status
    assert caught.value.message


def test_file_id_matches_compat_and_has_36_chars() -> None:
    for path in ("proofs/60/a.png", "60/файл.png", "", "a//b"):
        generated = storage_appwrite.file_id(path)
        assert len(generated) == 36
        assert generated.startswith("f_")
        # В compat-слое может быть 37 символов (без обрезки до Appwrite-лимита),
        # поэтому сравниваем префикс, который и является валидным fileId.
        assert generated == compat_file_id(path)[:36]


def test_storage_upload_download_remove_shapes(fakes: SimpleNamespace) -> None:
    path = "60/a.png"
    uploaded = storage_appwrite.upload_file(path, b"bytes", "image/png")

    assert uploaded == {
        "path": path,
        "file_id": storage_appwrite.file_id(path),
        "size": 5,
        "content_type": "image/png",
    }
    assert fakes.storage.calls[0] == (
        "create_file",
        ("proofs", storage_appwrite.file_id(path)),
    )
    assert storage_appwrite.download_file(path) == b"bytes"
    assert storage_appwrite.remove_file(path) == {"path": path, "removed": True}


def test_upload_conflict_replaces_existing_file(fakes: SimpleNamespace) -> None:
    fakes.state.conflict_once = True

    uploaded = storage_appwrite.upload_file("60/a.png", b"bytes", "image/png")

    assert uploaded["file_id"] == storage_appwrite.file_id("60/a.png")
    assert [call[0] for call in fakes.storage.calls] == [
        "create_file",
        "delete_file",
        "create_file",
    ]


def test_storage_errors_are_mapped(fakes: SimpleNamespace) -> None:
    with pytest.raises(storage_appwrite.AppwriteStorageNotFoundError) as missing:
        storage_appwrite.download_file("missing.png")
    assert missing.value.code == "file_not_found"
    assert missing.value.status == 404

    fakes.state.conflict_always = True
    with pytest.raises(storage_appwrite.AppwriteStorageConflictError) as conflict:
        storage_appwrite.upload_file("60/a.png", b"bytes")
    assert conflict.value.code == "file_already_exists"
    assert conflict.value.status == 409


def test_signed_url_is_internal_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(storage_appwrite.time, "time", lambda: 1000.0)
    path = "60/файл one.png"

    url = storage_appwrite.signed_url(path, expires_in=60)

    assert url == f"/storage/proofs/{quote(path, safe='')}?expires=1060"
    assert url.startswith("/storage/proofs/")
    assert "http" not in url
    assert "key" not in url
    assert "project" not in url
