import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.config import get_settings
from app.dependencies import get_current_user
from app.forms import body_field
from app.services import auth as auth_service
from app.services import auth_appwrite, lthub_accounts
from app.templating import templates

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

AUTH_REDIRECT = "/"


def _safe_next(value: str | None) -> str:
    """Only allow same-site absolute paths as a post-login destination."""
    target = (value or "").strip()
    if not target.startswith("/") or target.startswith("//"):
        return AUTH_REDIRECT
    if target.startswith(("/auth/login", "/auth/logout")):
        return AUTH_REDIRECT
    return target


def _error_message(exc: Exception) -> str:
    raw = getattr(exc, "message", None) or getattr(exc, "msg", None) or str(exc)
    logger.warning("Supabase auth error: %s (code=%s)", raw, getattr(exc, "code", None))
    return auth_service.friendly_auth_error(exc)


def _page(request: Request, name: str, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name=name,
        context={
            "error": ctx.pop("error", None),
            "info": ctx.pop("info", None),
            **ctx,
        },
    )


@router.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_page(
    request: Request, error: str | None = None, next: str | None = None
) -> HTMLResponse:
    target = _safe_next(next)
    if request.state.user:
        return RedirectResponse(target, status_code=303)
    return _page(request, "auth/login.html", email="", error=error, next=target)


@router.post("/login", response_class=HTMLResponse, include_in_schema=False)
async def login(request: Request) -> HTMLResponse:
    identifier = (await body_field(request, "email")).strip()
    password = await body_field(request, "password")
    target = _safe_next(await body_field(request, "next"))
    try:
        account = auth_service.resolve_login_account(identifier)
    except auth_service.LoginLookupUnavailableError:
        return _page(
            request,
            "auth/login.html",
            error="Сервис входа временно недоступен. Попробуйте позже.",
            email=identifier,
            next=target,
        )
    if account is None:
        return _page(
            request,
            "auth/login.html",
            error="Неверный email или пароль.",
            email=identifier,
            next=target,
        )
    profile_id, email = account
    session, error = _sign_in(email, password)
    if session is None and error is None:
        session, error = _sign_in_with_lthub_password(
            profile_id=profile_id, email=email, password=password
        )
    if session is None:
        return _page(
            request,
            "auth/login.html",
            error=error or "Неверный email или пароль.",
            email=identifier,
            next=target,
        )
    settings = get_settings()
    if (
        settings.appwrite_auth_enabled
        and settings.appwrite_initial_password
        and password == settings.appwrite_initial_password
    ):
        # После миграции у всех общий временный пароль: не пускаем в приложение,
        # пока пользователь не задаст собственный.
        response = RedirectResponse("/auth/force-reset", status_code=303)
        auth_service.set_auth_cookies(response, session)
        return response
    response = RedirectResponse(target, status_code=303)
    auth_service.set_auth_cookies(response, session)
    return response


def _sign_in(email: str, password: str) -> tuple[object | None, str | None]:
    """Вход по паролю в Supabase.

    Возвращает пару (сессия, текст ошибки). Текст ошибки — None, если пароль
    не подошёл; при сбое сети сообщение пользователю не показывается, чтобы
    не выдавать детали сервиса.
    """
    for attempt in range(2):
        try:
            client = auth_service.new_anon_client()
            res = client.auth.sign_in_with_password(
                {"email": email, "password": password}
            )
        except auth_service.AUTH_ERRORS as exc:
            if isinstance(exc, auth_service.AuthRetryableError) and attempt == 0:
                continue
            if auth_service.is_invalid_credentials_error(exc):
                return None, None
            return None, _error_message(exc)
        if res.session is None:
            # Ответ сервиса без сессии — сбой, а не ошибка введённых данных.
            return None, "Сервис входа временно недоступен. Попробуйте позже."
        return res.session, None
    return None, "Сервис входа временно недоступен. Попробуйте позже."


def _sign_in_with_lthub_password(
    *, profile_id: str, email: str, password: str
) -> tuple[object | None, str | None]:
    """Вход по паролю LTHub: пароль аккаунта берётся из LTHub.

    Для аккаунта, зарегистрированного через LTHub, GAL сверяет пароль с API
    LTHub и, если он верный, делает его паролем аккаунта в GAL.
    """
    try:
        service = auth_service.new_service_client()
    except auth_service.AUTH_ERRORS:
        return None, "Сервис входа временно недоступен. Попробуйте позже."
    try:
        identity = lthub_accounts.find_identity_for_login(
            service, profile_id=profile_id, email=email, strict=True
        )
    except auth_service.LoginLookupUnavailableError:
        return None, "Сервис входа временно недоступен. Попробуйте позже."
    if not identity:
        return None, None
    login = identity.get("lthub_login") or ""
    subject = identity.get("subject") or ""
    target_profile = identity.get("profile_id") or profile_id
    result = lthub_accounts.verify_password(
        login, password, expected_subject=subject or None
    )
    if result == lthub_accounts.PASSWORD_OK:
        if not lthub_accounts.mirror_password(
            service, target_profile, subject, password
        ):
            return (
                None,
                "Не удалось синхронизировать пароль с Supabase. Попробуйте позже.",
            )
        return _sign_in(email, password)
    if result == lthub_accounts.PASSWORD_RATE_LIMITED:
        return None, "Слишком много попыток входа в LTHub. Попробуйте позже."
    if result == lthub_accounts.PASSWORD_UNAVAILABLE:
        return (
            None,
            "LTHub сейчас недоступен. Попробуйте позже или войдите через LTHub.",
        )
    if result == lthub_accounts.PASSWORD_REJECTED:
        return None, None
    # Неизвестный исход проверки — сбой сервиса, а не неверный пароль.
    return None, "Сервис входа временно недоступен. Попробуйте позже."


@router.get("/register", response_class=HTMLResponse, include_in_schema=False)
def register_page(request: Request, next: str | None = None) -> HTMLResponse:
    target = _safe_next(next)
    if request.state.user:
        return RedirectResponse(target, status_code=303)
    return _page(
        request,
        "auth/register.html",
        username="",
        display_name="",
        email="",
        next=target,
    )


@router.post("/register", response_class=HTMLResponse, include_in_schema=False)
async def register(request: Request) -> HTMLResponse:
    username = (await body_field(request, "username")).strip()
    display_name = (await body_field(request, "display_name")).strip()
    email = (await body_field(request, "email")).strip()
    password = await body_field(request, "password")
    password_confirm = await body_field(request, "password_confirm")
    target = _safe_next(await body_field(request, "next"))
    form = {
        "username": username,
        "display_name": display_name,
        "email": email,
        "next": target,
    }
    if password_confirm and password != password_confirm:
        return _page(
            request, "auth/register.html", error="Пароли не совпадают.", **form
        )
    username_error = auth_service.validate_username(username)
    if username_error:
        return _page(request, "auth/register.html", error=username_error, **form)
    email_error = auth_service.validate_email(email)
    if email_error:
        return _page(request, "auth/register.html", error=email_error, **form)
    if auth_service.is_reserved_service_email(email):
        return _page(
            request,
            "auth/register.html",
            error="Этот email зарезервирован для служебных аккаунтов.",
            **form,
        )
    created_user_id = ""
    try:
        if not auth_service.username_available(username):
            return _page(
                request,
                "auth/register.html",
                error="Это имя пользователя уже занято. Выберите другое.",
                **form,
            )
        client = auth_service.new_anon_client()
        res = client.auth.sign_up(
            {
                "email": email,
                "password": password,
                "options": {
                    "data": {"username": username, "display_name": display_name}
                },
            }
        )
        created_user_id = str(getattr(getattr(res, "user", None), "id", "") or "")
        if created_user_id:
            auth_service.ensure_user_profile(
                created_user_id, username=username, display_name=display_name
            )
    except auth_service.AUTH_ERRORS as exc:
        # Профиль не создался — не оставляем «висящего» auth-пользователя,
        # иначе повторная регистрация упрётся в занятый email.
        if created_user_id and get_settings().appwrite_auth_enabled:
            try:
                auth_appwrite.delete_user_by_id(created_user_id)
            except Exception:  # noqa: BLE001 - компенсация best-effort
                logger.warning("Failed to roll back user %s", created_user_id)
        return _page(request, "auth/register.html", error=_error_message(exc), **form)
    session = res.session
    if session is not None:
        response = RedirectResponse(target, status_code=303)
        auth_service.set_auth_cookies(response, session)
        return response
    return _page(
        request,
        "auth/register.html",
        info="Регистрация завершена. Подтвердите email, перейдя по ссылке из письма.",
        **form,
    )


@router.get("/recover", response_class=HTMLResponse, include_in_schema=False)
def recover_page(request: Request) -> HTMLResponse:
    return _page(request, "auth/recover.html", email="")


@router.post("/recover", response_class=HTMLResponse, include_in_schema=False)
async def recover(request: Request) -> HTMLResponse:
    email = (await body_field(request, "email")).strip()
    options = {}
    settings = get_settings()
    # В production не выводим URL сброса из Host-заголовка (password reset
    # poisoning): если APP_URL не задан, redirect_to опускаем — Supabase
    # использует настроенный SITE_URL. Fallback на origin допустим только в dev.
    app_url = settings.app_url.strip()
    if not app_url and not settings.is_production:
        app_url = str(request.base_url).rstrip("/")
    if app_url:
        options["redirect_to"] = f"{app_url.rstrip('/')}/auth/update-password"
    try:
        client = auth_service.new_anon_client()
        client.auth.reset_password_for_email(email, options=options)
    except auth_service.AUTH_ERRORS as exc:
        return _page(
            request, "auth/recover.html", error=_error_message(exc), email=email
        )
    return _page(
        request,
        "auth/recover.html",
        info="Если такой email зарегистрирован, мы отправили ссылку для сброса пароля.",
        email="",
    )


@router.get("/update-password", response_class=HTMLResponse, include_in_schema=False)
def update_password_page(request: Request) -> HTMLResponse:
    """Страница завершения сброса пароля."""
    settings = get_settings()
    if settings.appwrite_auth_enabled:
        user_id = (request.query_params.get("userId") or "").strip()
        secret = (request.query_params.get("secret") or "").strip()
        return _page(
            request,
            "auth/update_password_appwrite.html",
            user_id=user_id,
            secret=secret,
        )
    return _page(
        request,
        "auth/update_password.html",
        supabase_url=settings.supabase_url,
        supabase_anon_key=settings.supabase_anon_key,
    )


@router.post("/update-password", response_class=HTMLResponse, include_in_schema=False)
async def update_password_submit(request: Request) -> HTMLResponse:
    settings = get_settings()
    if not settings.appwrite_auth_enabled:
        # Для Supabase сброс по-прежнему делается на клиенте через SDK/REST.
        return RedirectResponse("/auth/update-password", status_code=303)
    user_id = (await body_field(request, "userId")).strip()
    secret = (await body_field(request, "secret")).strip()
    password = await body_field(request, "password")
    password_confirm = await body_field(request, "password_confirm")
    if password != password_confirm:
        return _page(
            request,
            "auth/update_password_appwrite.html",
            user_id=user_id,
            secret=secret,
            error="Пароли не совпадают.",
        )
    if len(password) < 8:
        return _page(
            request,
            "auth/update_password_appwrite.html",
            user_id=user_id,
            secret=secret,
            error="Пароль должен быть не короче 8 символов.",
        )
    try:
        from app.services.auth_appwrite import AppwriteAuthError, update_recovery

        update_recovery(user_id, secret, password)
    except AppwriteAuthError:
        logger.debug("Appwrite update recovery failed", exc_info=True)
        return _page(
            request,
            "auth/update_password_appwrite.html",
            user_id=user_id,
            secret=secret,
            error="Ссылка недействительна или устарела. Запросите новую.",
        )
    return _page(
        request,
        "auth/login.html",
        info="Пароль изменён. Войдите с новым паролем.",
        email="",
        next="/",
    )


@router.post("/logout", include_in_schema=False)
def logout(request: Request) -> RedirectResponse:
    access = request.cookies.get(auth_service.SESSION_COOKIE)
    refresh = request.cookies.get(auth_service.REFRESH_COOKIE)
    if access and refresh:
        try:
            auth_service.new_user_client(access, refresh).auth.sign_out()
        except auth_service.AUTH_ERRORS:
            logger.debug("Supabase sign_out failed during logout", exc_info=True)
    response = RedirectResponse(AUTH_REDIRECT, status_code=303)
    auth_service.clear_auth_cookies(response)
    return response


@router.get("/me", response_class=JSONResponse)
def me(
    user: Annotated[auth_service.CurrentUser, Depends(get_current_user)],
) -> JSONResponse:
    return JSONResponse(
        content={
            "id": user.id,
            "email": user.email,
            "username": user.username,
            "display_name": user.display_name,
            "role": user.role,
            "avatar_url": user.avatar_url,
        }
    )
