"""Appwrite Function-зеркало GAL.

адаптер принимает HTTP-запрос из рантайма Appwrite и вызывает тот же
FastAPI-объект `app.main:app`, который работает на Vercel. База данных,
авторизация и Storage остаются в прежнем Supabase — функция только
перенаправляет запросы в процесс приложения.

Entrypoint: main.py -> main(context)
"""

from __future__ import annotations

import os
import ssl
import sys
from typing import Any
from urllib.parse import urlsplit

import httpcore
import httpx
from httpcore._backends.auto import AutoBackend

# Внешний прокси aw2 обрывает ответы после ~5 с, поэтому на прямой запрос к
# Supabase отводим 2 с: при таймауте страница всё равно будет загружена через
# Vercel-fallback, а суммарное время уложится в лимит ингресса.
os.environ.setdefault("SUPABASE_TIMEOUT_SECONDS", "2.0")

# Vercel использует более надёжный маршрут к Supabase. Когда aw2 → Supabase
# отдаёт 503, зеркало повторяет read-only GET через Vercel и возвращает его
# ответ как свой. POST/ auth-запросы не проксируются: сессии и CSRF-куки
# привязаны к домену, а мутирующие запросы нельзя безопасно проиграть.
_VERCEL_FALLBACK_URL = (
    os.environ.get("VERCEL_FALLBACK_URL") or "https://gal-inky.vercel.app"
).rstrip("/")
_VERCEL_FALLBACK_TIMEOUT = float(
    os.environ.get("VERCEL_FALLBACK_TIMEOUT_SECONDS", "4.0")
)
# DNS gal-inky.vercel.app указывает на адреса, недоступные из сети Appwrite.
# Альтернативный anycast-IP Vercel принимает тот же SNI и маршрутизирует
# запрос к тому же проекту; TLS-сертификат остаётся валидным.
_VERCEL_FALLBACK_IP = os.environ.get("VERCEL_FALLBACK_IP") or "66.33.60.34"
_FALLBACK_PATHS = frozenset(
    {
        "/",
        "/achievements",
        "/leaderboard",
        "/users",
        "/submissions",
        "/top5",
    }
)

# open-runtimes загружает точку входа как пакет `function.main`, поэтому
# каталог функции не становится корнем импорта: `from app.main ...` падает
# с `ModuleNotFoundError: app`. Добавляем каталог адаптера в sys.path явно.
_FUNCTION_DIR = os.path.dirname(os.path.abspath(__file__))
if _FUNCTION_DIR not in sys.path:
    sys.path.insert(0, _FUNCTION_DIR)

from app.main import app as asgi_app

_TRANSPORT = httpx.ASGITransport(app=asgi_app, raise_app_exceptions=False)
_BASE_URL = os.environ.get("MIRROR_BASE_URL", "http://appwrite.local")

# Заголовки, которые нельзя передавать внутреннему ASGI-приложению:
# служебные заголовки Appwrite/open-runtimes и hop-by-hop поля.
_DROP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)


def _request_headers(context: Any) -> dict[str, str]:
    raw = getattr(context.req, "headers", None) or {}
    headers: dict[str, str] = {}
    for key, value in raw.items():
        lower = str(key).lower()
        if lower in _DROP_HEADERS:
            continue
        if lower.startswith(("x-open-runtimes-", "x-appwrite-")):
            continue
        headers[lower] = str(value)
    return headers


def _target(context: Any) -> str:
    path = getattr(context.req, "path", None) or "/"
    if not path.startswith("/"):
        path = "/" + path
    query = getattr(context.req, "query_string", None) or ""
    return path + ("?" + query if query else "")


def _fallback_target(target: str) -> str | None:
    """Возвращает target для fallback только на безопасные read-only GET."""
    path = target.split("?", 1)[0]
    if path in _FALLBACK_PATHS or any(
        path.startswith(prefix + "/") for prefix in _FALLBACK_PATHS if prefix != "/"
    ):
        return target
    return None


def _vercel_transport() -> httpx.AsyncHTTPTransport:
    """Transport с PINNED-адресом Vercel и исходным SNI."""
    vercel_host = urlsplit(_VERCEL_FALLBACK_URL).hostname

    class _PinnedBackend(AutoBackend):
        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> Any:
            if host == vercel_host and _VERCEL_FALLBACK_IP:
                host = _VERCEL_FALLBACK_IP
            return await super().connect_tcp(
                host, port, timeout, local_address, socket_options
            )

    transport = httpx.AsyncHTTPTransport(verify=True)
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=ssl.create_default_context(),
        network_backend=_PinnedBackend(),
        max_connections=10,
        max_keepalive_connections=5,
    )
    return transport


def _rewrite_fallback_body(body: bytes, content_type: str) -> bytes:
    """Заменяем в HTML REFERENCE-ссылки Vercel на публичный домен зеркала."""
    if "html" not in content_type.lower():
        return body
    vercel_host = urlsplit(_VERCEL_FALLBACK_URL).netloc
    if not vercel_host:
        return body
    return body.replace(vercel_host.encode(), b"gal.ravva.su")


async def _vercel_fallback(
    context: Any, method: str, target: str, headers: dict[str, str]
) -> httpx.Response | None:
    fallback_target = _fallback_target(target)
    context.log(
        f"fallback check: method={method} target={target} allowed={bool(fallback_target)}"
    )
    if method not in {"GET", "HEAD"} or fallback_target is None:
        return None
    forwarded = {
        key: value
        for key, value in headers.items()
        if key
        not in {
            "authorization",
            "cookie",
            "host",
            "x-forwarded-host",
            "x-forwarded-proto",
        }
    }
    forwarded["host"] = urlsplit(_VERCEL_FALLBACK_URL).netloc
    # Просим Vercel отдать незакомпрессированное тело: aw2 всё равно сгзипрует
    # ответ для браузера, а лишний слой br давал «краказябры». brotli в зависимостях
    # оставлен как страховка — httpx декодирует br, если Vercel проигнорирует identity.
    forwarded["accept-encoding"] = "identity"
    try:
        async with httpx.AsyncClient(
            transport=_vercel_transport(),
            base_url=_VERCEL_FALLBACK_URL,
            follow_redirects=False,
            timeout=httpx.Timeout(_VERCEL_FALLBACK_TIMEOUT),
        ) as client:
            response = await client.request(method, fallback_target, headers=forwarded)
    except httpx.HTTPError as exc:
        context.error(f"vercel fallback failed: {exc!r}")
        return None
    if response.status_code >= 500:
        return None
    body = _rewrite_fallback_body(
        bytes(response.content), response.headers.get("content-type", "")
    )
    # httpx уже декодировал gzip/br. Убираем исходные hop-by-hop заголовки,
    # иначе повторная сборка httpx.Response попытается декодировать тело ещё раз.
    headers = {
        key: value
        for key, value in response.headers.items()
        if key.lower()
        not in {"content-length", "content-encoding", "transfer-encoding", "connection"}
    }
    cookies = response.headers.get_list("set-cookie")
    if cookies:
        headers["set-cookie"] = ", ".join(cookies)
    return httpx.Response(
        response.status_code,
        headers=headers,
        content=body,
        request=response.request,
    )


def _body(context: Any) -> bytes:
    binary = getattr(context.req, "body_binary", None)
    if isinstance(binary, (bytes, bytearray)):
        return bytes(binary)
    text = getattr(context.req, "body_text", None)
    if text is None:
        text = getattr(context.req, "body_raw", None)
    if text is None:
        text = getattr(context.req, "body", None)
    if isinstance(text, (dict, list)):
        import json

        return json.dumps(text).encode("utf-8")
    return str(text or "").encode("utf-8")


def _response_headers(response: httpx.Response) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in response.headers.items():
        lower = key.lower()
        if lower in {
            "content-length",
            "content-encoding",
            "transfer-encoding",
            "connection",
        }:
            continue
        if lower == "set-cookie":
            # Рантайм open-runtimes v5 поддерживает список значений — это
            # единственный способ сохранить несколько Set-Cookie (сессия,
            # refresh, CSRF) без потери.
            result[lower] = list(response.headers.get_list("set-cookie"))
            continue
        result[lower] = value
    return result


async def main(context: Any) -> Any:
    """Точка входа Appwrite Function (асинхронный рантайм v5)."""
    method = (getattr(context.req, "method", "GET") or "GET").upper()
    target = _target(context)
    context.log(f"mirror {method} {target}")

    try:
        async with httpx.AsyncClient(
            transport=_TRANSPORT,
            base_url=_BASE_URL,
            follow_redirects=False,
            timeout=httpx.Timeout(60.0),
        ) as client:
            response = await client.request(
                method,
                target,
                headers=_request_headers(context),
                content=_body(context),
            )
    except Exception as exc:  # noqa: BLE001 — граница рантайма, логируем всё
        context.error(f"mirror dispatch failed: {exc!r}")
        return context.res.text(
            "Mirror upstream error",
            500,
            {"content-type": "text/plain"},
        )

    if response.status_code == 503:
        fallback = await _vercel_fallback(
            context, method, target, _request_headers(context)
        )
        if fallback is not None:
            response = fallback
            context.log("vercel fallback used")

    return context.res.binary(
        bytes(response.content),
        response.status_code,
        _response_headers(response),
    )
