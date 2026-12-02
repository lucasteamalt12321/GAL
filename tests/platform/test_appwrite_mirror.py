from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "appwrite" / "functions" / "gal-mirror" / "main.py"
REQUIREMENTS = ROOT / "appwrite" / "functions" / "gal-mirror" / "requirements.txt"


def test_mirror_honors_supabase_timeout_before_app_import() -> None:
    script = """
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("gal_mirror_adapter", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

from app.config import get_settings

assert get_settings().supabase_timeout_seconds == 6.0
"""
    env = os.environ.copy()
    env["SUPABASE_TIMEOUT_SECONDS"] = "6.0"
    result = subprocess.run(
        [sys.executable, "-c", script, str(ADAPTER)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_mirror_defaults_supabase_timeout_before_app_import() -> None:
    script = """
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("gal_mirror_adapter", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

from app.config import get_settings

assert get_settings().supabase_timeout_seconds == 2.0
"""
    env = os.environ.copy()
    env.pop("SUPABASE_TIMEOUT_SECONDS", None)
    result = subprocess.run(
        [sys.executable, "-c", script, str(ADAPTER)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_vercel_fallback_requests_uncompressed_body() -> None:
    """Без identity браузер получил бы br-байты под одним слоем gzip от aw2."""
    script = """
import asyncio
import importlib.util
import sys

import httpx

spec = importlib.util.spec_from_file_location("gal_mirror_adapter", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

captured = {}


class FakeClient:
    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def request(self, method, target, headers):
        captured.update(headers)
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8", "content-encoding": "br"},
            content="<html>ok</html>".encode(),
            request=httpx.Request(method, "https://gal-inky.vercel.app" + target),
        )


class FakeContext:
    def log(self, *args):
        pass

    def error(self, *args):
        pass


module.httpx.AsyncClient = FakeClient
module._vercel_transport = lambda: object()
response = asyncio.run(
    module._vercel_fallback(
        FakeContext(),
        "GET",
        "/leaderboard",
        {"accept-encoding": "gzip, deflate, br"},
    )
)

assert response is not None
assert captured["accept-encoding"] == "identity"
assert response.content == b"<html>ok</html>"
assert "content-encoding" not in response.headers
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(ADAPTER)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_runtime_can_decode_brotli_from_vercel() -> None:
    requirements = REQUIREMENTS.read_text(encoding="utf-8")
    assert any(line.startswith("brotli") for line in requirements.splitlines())


def test_mirror_dependencies_include_appwrite_sdk() -> None:
    requirements = REQUIREMENTS.read_text(encoding="utf-8")
    assert any(line.startswith("appwrite>=") for line in requirements.splitlines())
