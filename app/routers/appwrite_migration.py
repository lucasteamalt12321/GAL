"""Временные маршруты перехода на self-hosted Appwrite.

* ``/storage/proofs/...`` — серверный прокси приватного бакета. Наружу отдаётся
  подписанный внутренний URL, API-ключ Appwrite в ответе не участвует.
* ``/auth/force-reset`` — временная страница смены пароля для пользователей,
  перенесённых из Supabase Auth с общим паролем.
* ``/auth/reset-password`` — первичная установка пароля по никнейму. Работает
  без входа и только пока у аккаунта пустой пароль; повторно страница
  отказывает, чтобы нельзя было перехватить уже настроенный аккаунт.
"""

from __future__ import annotations

import hashlib
import hmac
import mimetypes
import secrets
import time
from urllib.parse import unquote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.config import get_settings
from app.forms import body_field
from app.templating import templates

router = APIRouter(tags=["appwrite-migration"])


def _signature(path: str, expires: int) -> str:
    settings = get_settings()
    secret = settings.appwrite_key.encode("utf-8")
    return hmac.new(secret, f"{path}:{expires}".encode(), hashlib.sha256).hexdigest()[
        :32
    ]


@router.get("/storage/proofs/{path:path}", include_in_schema=False)
def proof_proxy(request: Request, path: str, expires: int, sig: str) -> Response:
    settings = get_settings()
    if not settings.appwrite_backend_enabled:
        return Response(status_code=404)

    clean_path = unquote(path).lstrip("/")
    if not clean_path or ".." in clean_path.split("/") or clean_path.startswith("."):
        return Response(status_code=400)

    expected = _signature(clean_path, expires)
    if not secrets.compare_digest(sig, expected):
        return Response(status_code=403)
    if expires < int(time.time()):
        return Response(status_code=403)

    from app.services.storage_appwrite import AppwriteStorageError, download_file

    try:
        content = download_file(clean_path)
    except AppwriteStorageError:
        return Response(status_code=404)

    content_type = mimetypes.guess_type(clean_path)[0] or "application/octet-stream"
    return Response(
        content=content,
        media_type=content_type,
        headers={"Cache-Control": "private, max-age=600"},
    )


@router.get("/auth/force-reset", response_class=HTMLResponse, include_in_schema=False)
def force_reset_page(request: Request, error: str | None = None) -> HTMLResponse:
    settings = get_settings()
    if not settings.appwrite_auth_enabled:
        return RedirectResponse("/", status_code=303)
    if not request.state.user:
        return RedirectResponse("/auth/login?next=/auth/force-reset", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="auth/force_reset.html",
        context={
            "error": error,
            "user": request.state.user,
            "initial_password": settings.appwrite_initial_password,
        },
    )


@router.post("/auth/force-reset", response_class=HTMLResponse, include_in_schema=False)
async def force_reset(request: Request) -> HTMLResponse:
    settings = get_settings()
    if not settings.appwrite_auth_enabled:
        return RedirectResponse("/", status_code=303)
    if not request.state.user:
        return RedirectResponse("/auth/login?next=/auth/force-reset", status_code=303)

    password = (await body_field(request, "password")).strip()
    confirm = (await body_field(request, "password2")).strip()
    error: str | None = None
    if len(password) < 8:
        error = "Пароль должен быть не короче 8 символов."
    elif password != confirm:
        error = "Пароли не совпадают."
    elif password == settings.appwrite_initial_password:
        error = "Временный пароль нельзя использовать повторно. Придумайте новый."

    if error is None:
        from app.services.auth_appwrite import (
            AppwriteAuthError,
            update_user_by_id,
        )

        try:
            # Пароль меняет доверенный сервер по id из проверенной сессии:
            # Appwrite требует oldPassword для Account.update_password, а
            # временный пароль пользователь как раз и должен заменить.
            update_user_by_id(str(request.state.user.id), {"password": password})
        except AppwriteAuthError as exc:
            error = f"Не удалось сохранить пароль: {str(exc)[:200]}"
        else:
            return RedirectResponse("/?password_changed=1", status_code=303)

    return templates.TemplateResponse(
        request=request,
        name="auth/force_reset.html",
        context={
            "error": error,
            "user": request.state.user,
            "initial_password": settings.appwrite_initial_password,
        },
    )


@router.get(
    "/auth/reset-password", response_class=HTMLResponse, include_in_schema=False
)
def reset_password_page(request: Request, error: str | None = None) -> HTMLResponse:
    settings = get_settings()
    if not settings.appwrite_auth_enabled:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="auth/reset_password.html",
        context={"error": error, "username": "", "done": False},
    )


@router.post(
    "/auth/reset-password", response_class=HTMLResponse, include_in_schema=False
)
async def reset_password(request: Request) -> HTMLResponse:
    """Первичная установка пароля по никнейму, без входа и без oldPassword.

    Страница намеренно не требует аутентификации: после cutover у всех
    пользователей пустой пароль, поэтому войти для смены они не могут.
    Защита от перехвата — проверка, что пароль у аккаунта ещё пустой:
    повторно установить пароль через эту страницу нельзя.
    """
    settings = get_settings()
    if not settings.appwrite_auth_enabled:
        return RedirectResponse("/", status_code=303)

    from app.services import auth as auth_service
    from app.services import auth_appwrite

    username = (await body_field(request, "username")).strip()
    password = (await body_field(request, "password")).strip()
    confirm = (await body_field(request, "password2")).strip()

    def render(error: str | None = None, done: bool = False) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="auth/reset_password.html",
            context={"error": error, "username": username, "done": done},
        )

    if not username:
        return render("Укажите никнейм.")
    if password != confirm:
        return render("Пароли не совпадают.")
    if len(password) < 8:
        return render("Пароль должен быть не короче 8 символов.")

    try:
        account = auth_service.resolve_login_account(username)
    except (*auth_service.AUTH_ERRORS, auth_service.LoginLookupUnavailableError):
        return render("Сервис входа временно недоступен. Попробуйте позже.")

    if account is None or not account[0]:
        return render("Пользователь с таким никнеймом не найден.")

    profile_id = account[0]
    try:
        if auth_appwrite.has_password(profile_id):
            return render(
                "Пароль уже установлен. Эта страница работает только для "
                "аккаунтов без пароля."
            )
        auth_appwrite.update_user_by_id(profile_id, {"password": password})
    except auth_appwrite.AppwriteAuthError:
        return render("Не удалось сохранить пароль. Попробуйте позже.")

    return render(done=True)
