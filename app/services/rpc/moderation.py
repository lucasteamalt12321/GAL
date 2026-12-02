"""RPC правки и очистки заявок."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.database.results import ExecResult
from app.services.rpc import runtime as d


def set_completion_comment(client, params: Mapping[str, Any]) -> ExecResult:
    completion_id = d._as_int(params.get("p_completion_id"))
    if completion_id is None:
        d._fail("COMPLETION_NOT_FOUND", "22023")
    completion = d._find_one(client, "achievement_completions", [("id", completion_id)])
    if completion is None:
        d._fail("COMPLETION_NOT_FOUND", "22023")
    actor = d._resolve_actor(client, params)
    if str(completion.get("user_id")) != str(actor) and not d._is_privileged(client):
        d._fail("PERMISSION_DENIED", "42501")
    updated = d._update_row(
        client,
        "achievement_completions",
        "id",
        completion_id,
        {"comment": d._normalize_comment(params.get("p_comment"))},
    )
    return ExecResult(updated)


def remove_completion_proofs(client, params: Mapping[str, Any]) -> ExecResult:
    completion_id = d._as_int(params.get("p_completion_id"))
    if completion_id is None:
        d._fail("COMPLETION_NOT_FOUND", "22023")
    completion = d._find_one(client, "achievement_completions", [("id", completion_id)])
    if completion is None:
        d._fail("COMPLETION_NOT_FOUND", "22023")
    actor = d._resolve_actor(client, params)
    if str(completion.get("user_id")) != str(actor) and not d._is_privileged(client):
        d._fail("PERMISSION_DENIED", "42501")
    proof_ids = params.get("p_proof_ids") or []
    removed: list[dict] = []
    for proof_id in proof_ids:
        removed.extend(
            d._delete_where(
                client,
                "proofs",
                [("id", d._as_int(proof_id)), ("completion_id", completion_id)],
            )
        )
    return ExecResult(removed)


def reset_rejected_completion(client, params: Mapping[str, Any]) -> ExecResult:
    d._require_moderator(client)
    achievement_id = d._as_int(params.get("p_achievement_id"))
    user_id = d._resolve_actor(client, params)
    removed = d._delete_where(
        client,
        "achievement_completions",
        [
            ("achievement_id", achievement_id),
            ("user_id", user_id),
            ("status", "rejected"),
        ],
    )
    return ExecResult(removed)


def remove_empty_pending_completion(client, params: Mapping[str, Any]) -> ExecResult:
    completion_id = d._as_int(params.get("p_completion_id"))
    if completion_id is None:
        d._fail("COMPLETION_NOT_FOUND", "22023")
    completion = d._find_one(client, "achievement_completions", [("id", completion_id)])
    if completion is None:
        d._fail("COMPLETION_NOT_FOUND", "22023")
    actor = d._resolve_actor(client, params)
    if str(completion.get("user_id")) != str(actor) and not d._is_privileged(client):
        d._fail("PERMISSION_DENIED", "42501")
    proofs = d._select_rows(
        client, "proofs", filters=[("completion_id", completion_id)], limit=1
    )
    if proofs:
        d._fail("PROOFS_EXIST", "23514")
    removed = d._delete_where(
        client,
        "achievement_completions",
        [("id", completion_id), ("status", "pending")],
    )
    return ExecResult(removed)
