"""Результаты запросов, общие для Supabase и Appwrite-адаптеров."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class ExecResult:
    """Минимальная замена ``APIResponse`` из supabase-py.

    ``client`` — запись/записи, ``count`` — точное число строк без учёта
    ``limit``/``range`` (используется пагинацией каталога).
    """

    data: Any
    count: int | None = None
