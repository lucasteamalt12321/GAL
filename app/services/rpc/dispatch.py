"""Диспетчер серверных RPC для Appwrite.

Модуль переносит SQL/триггерную бизнес-логику GAL на Python. Обработчики
работают через ``AppwriteCompatClient`` и не вызывают ``client.rpc()``
рекурсивно: единственная точка входа — :func:`dispatch_rpc`.

Appwrite Databases не предоставляет транзакций. Поэтому все проверки и
дедупликация выполняются до разрушающих записей, а составные операции
(например, отправка прохождения) при сбое откатываются компенсирующими
действиями. Между параллельными запросами остаётся небольшое окно гонки:
уникальность отпечатка и числовых идентификаторов дополнительно должна
поддерживаться схемой/фоновой сверкой.

Общие помощники живут в :mod:`app.services.rpc.runtime`, чтобы обработчики
не импортировали диспетчер и не создавали цикл модулей.
"""

from __future__ import annotations

from app.database.results import ExecResult

# Обработчики импортируются в конце: они используют только ``runtime``,
# поэтому цикла с этим модулем больше нет.
from app.services.rpc import completions as _completions
from app.services.rpc import evaluation as _evaluation
from app.services.rpc import moderation as _moderation
from app.services.rpc import ranking as _ranking
from app.services.rpc import top5 as _top5
from app.services.rpc.runtime import (  # noqa: F401 - реэкспорт для совместимости
    FETCH_PAGE_SIZE,
    MAX_COMMENT_LENGTH,
    PROOF_TYPES,
    RpcError,
    _as_float,
    _as_int,
    _canonical_text,
    _canonical_url,
    _client_role,
    _completion_payload,
    _delete_where,
    _fail,
    _fetch_all,
    _find_one,
    _fingerprint_conflict,
    _has_comment,
    _insert_row,
    _is_privileged,
    _next_id,
    _normalize_comment,
    _normalize_proofs,
    _now_iso,
    _proof_content_hash,
    _proof_set,
    _register_submission_fingerprint,
    _require_actor,
    _require_moderator,
    _require_service_role,
    _resolve_actor,
    _row_id,
    _rows,
    _scalar_result,
    _select_rows,
    _sha256,
    _store_fingerprint,
    _submission_fingerprint,
    _update_row,
)

_RPC_HANDLERS = {
    # read
    "achievement_completers": _completions.achievement_completers,
    "user_completed_achievements": _completions.user_completed_achievements,
    "player_leaderboard": _ranking.player_leaderboard,
    "player_leaderboard_page": _ranking.player_leaderboard_page,
    "player_leaderboard_search_page": _ranking.player_leaderboard_search_page,
    "refresh_legacy_submission_fingerprints": (
        _completions.refresh_legacy_submission_fingerprints
    ),
    # write: completions
    "submit_completion_with_proofs": _completions.submit_completion_with_proofs,
    "submit_evaluation": _evaluation.submit_evaluation,
    "set_completion_comment": _moderation.set_completion_comment,
    "remove_completion_proofs": _moderation.remove_completion_proofs,
    "reset_rejected_completion": _moderation.reset_rejected_completion,
    "remove_empty_pending_completion": _moderation.remove_empty_pending_completion,
    "apply_completion_evaluation": _evaluation.apply_completion_evaluation,
    # write: ranking / top5
    "recompute_ranks": _ranking.recompute_ranks,
    "apply_bt_ratings": _ranking.apply_bt_ratings,
    "apply_temporary_ratings": _top5.apply_temporary_ratings,
}


def dispatch_rpc(name: str, params: dict, client) -> ExecResult:
    """Выполняет RPC по имени с параметрами PostgREST.

    ``params`` может содержать служебный ``_actor_id`` для серверных вызовов;
    остальные ключи повторяют имена SQL-функций (``p_*``).
    """
    handler = _RPC_HANDLERS.get(name)
    if handler is None:
        raise NotImplementedError(f"RPC '{name}' is not implemented")
    if client is None or not hasattr(client, "table"):
        raise TypeError("dispatch_rpc requires an AppwriteCompatClient-like client")
    return handler(client, params or {})
