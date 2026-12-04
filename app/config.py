from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "GAL"
    app_version: str = "1.10.0"
    app_env: str = "development"
    app_url: str = ""

    supabase_url: str = ""
    supabase_anon_key: str = ""
    supabase_service_role_key: str = ""
    supabase_jwt_secret: str = ""

    # Таймаут одного PostgREST-запроса (сек). Библиотека по умолчанию ждёт
    # 120 с, поэтому при сбое Supabase страница висела минуты и падала с
    # httpx.ReadTimeout → 500. Держим значение с запасом ниже лимита функции.
    supabase_timeout_seconds: float = 6.0

    # Часовой пояс отображения дат в UI (смещение от UTC, часы).
    display_utc_offset_hours: int = 3

    # Суммарный лимит вложенных файлов одной заявки на прохождение (байт).
    # Несколько файлов считаются вместе: 16 МБ на всю отправку.
    # На Vercel тело запроса обрезается примерно на 4.5 МБ, поэтому для
    # этого деплоя лимит задаётся переменной окружения (см. .env.example).
    max_attachment_bytes: int = 16 * 1024 * 1024
    # Максимальное число файлов в одной заявке на прохождение.
    max_files_per_completion: int = 10
    # Максимальная длина комментария к прохождению (символов).
    max_comment_length: int = 2000

    # Кластерный бутстрэп для погрешности Bradley–Terry. 0 отключает расчёт;
    # фактическое число реплик дополнительно ограничивается объёмом данных.
    bt_bootstrap_replicates: int = 200
    bt_bootstrap_seed: int = 20260101

    # LTHub OAuth (публичный PKCE-клиент, без client_secret).
    lthub_oauth_enabled: bool = True
    lthub_client_id: str = "gal"
    lthub_authorize_url: str = "https://lthub.vercel.app/oauth/authorize"
    lthub_token_url: str = "https://lthub.vercel.app/oauth/token"
    lthub_userinfo_url: str = "https://lthub.vercel.app/oauth/userinfo"
    # Пусто — берётся APP_URL (или origin запроса) + /auth/lthub/callback.
    lthub_redirect_uri: str = ""

    # --- Appwrite (self-hosted, primary database target) ---
    appwrite_endpoint: str = "https://aw2.ravva.su/v1"
    appwrite_project_id: str = "6b019993003c1f1df715"
    appwrite_api_key: str = ""
    appwrite_token: str = ""  # alias from .env.local
    appwrite_database_id: str = "gal"
    appwrite_storage_bucket_id: str = "proofs"
    database_backend: str = "supabase"  # supabase | appwrite | dual
    auth_backend: str = "supabase"  # supabase | appwrite
    # Общий пароль для пользователей, перенесённых из Supabase Auth.
    # После входа пользователя нужно отправить на страницу сброса.
    appwrite_initial_password: str = "12345678"

    # API LTHub: проверка пароля аккаунта, зарегистрированного через LTHub.
    # Пароль берётся из LTHub — GAL сверяет его с API LTHub и принимает как
    # пароль аккаунта в GAL.
    lthub_api_base_url: str = "https://lthub.vercel.app"
    # Пусто — берётся LTHUB_API_BASE_URL + /api/auth/login.
    lthub_login_url: str = ""
    lthub_password_check_enabled: bool = True
    lthub_request_timeout_seconds: float = 6.0

    # OAuth-провайдер GAL для LTHub (authorization code + PKCE, public client).
    oauth_provider_enabled: bool = True
    oauth_lthub_client_id: str = "lthub"
    # Дополнительные redirect_uri через запятую (базовые заданы в сервисе).
    oauth_lthub_redirect_uris: str = ""

    @property
    def is_production(self) -> bool:
        """Единая точка истины для production-поведения.

        Раньше сравнение было строгим (`app_env == "production"`), поэтому
        опечатка (`prod`, `Production`, значение с пробелом) молча выключала
        CSRF-защиту и флаг Secure у cookies — fail-open.
        """
        return self.app_env.strip().lower() == "production"

    @property
    def supabase_configured(self) -> bool:
        return bool(self.supabase_url and self.supabase_anon_key)

    @property
    def service_role_configured(self) -> bool:
        # У Appwrite нет service-role ключа: приложение ходит серверным
        # API-ключом проекта, который и даёт привилегированный доступ.
        if self.appwrite_backend_enabled or self.appwrite_auth_enabled:
            return bool(self.appwrite_configured)
        return bool(self.supabase_url and self.supabase_service_role_key)

    @property
    def appwrite_key(self) -> str:
        return (self.appwrite_api_key or self.appwrite_token or "").strip()

    @property
    def appwrite_configured(self) -> bool:
        return bool(
            self.appwrite_endpoint and self.appwrite_project_id and self.appwrite_key
        )

    @property
    def appwrite_backend_enabled(self) -> bool:
        """Appwrite — основной или дополнительный бэкенд (dual-read)."""
        return self.database_backend.strip().lower() in {"appwrite", "dual"}

    @property
    def appwrite_auth_enabled(self) -> bool:
        return self.auth_backend.strip().lower() == "appwrite"


@lru_cache
def get_settings() -> Settings:
    return Settings()
