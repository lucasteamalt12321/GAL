"""RPC прохождений: отправка заявки, отпечатки, списки завершивших."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.database.results import ExecResult
from app.services.rpc import runtime as d


def _int(value: Any) -> int | None:
    return d._as_int(value)


def achievement_completers(client, params: Mapping[str, Any]) -> ExecResult:
    rows = d._select_rows(
        client,
        "achievement_completions",
        filters=[("achievement_id", d._as_int(params.get("p_achievement_id")))],
    )
    return ExecResult(
        [{"user_id": row.get("user_id")} for row in rows if row.get("user_id")]
    )


def user_completed_achievements(client, params: Mapping[str, Any]) -> ExecResult:
    rows = d._select_rows(
        client,
        "achievement_completions",
        filters=[
            ("user_id", str(params.get("p_user_id") or "")),
            ("status", "approved"),
        ],
    )
    return ExecResult(
        [
            {"achievement_id": row.get("achievement_id")}
            for row in rows
            if row.get("achievement_id")
        ]
    )


def refresh_legacy_submission_fingerprints(
    client, params: Mapping[str, Any]
) -> ExecResult:
    updated = 0
    for table, submission_type in (
        ("achievement_completions", "achievement"),
        ("evaluations", "evaluation"),
    ):
        for row in d._fetch_all(client, table):
            achievement_id = d._as_int(row.get("achievement_id"))
            if achievement_id is None:
                continue
            proofs = d._select_rows(
                client, "proofs", filters=[("completion_id", row.get("id"))]
            )
            payload = d._completion_payload(
                achievement_id=achievement_id,
                requested_harder_count=d._as_int(row.get("requested_harder_count")),
                proofs_visible=bool(row.get("proofs_visible")),
                comment=row.get("comment"),
                proofs=proofs,
            )
            d._register_submission_fingerprint(
                client,
                submission_type=submission_type,
                submitter_id=str(row.get("user_id") or ""),
                submission_id=d._row_id(row, "id") or 0,
                attempt_no=d._as_int(row.get("submission_attempt"), 1) or 1,
                payload=payload,
                ignore_existing=True,
            )
            updated += 1
    return d._scalar_result("refresh_legacy_submission_fingerprints", updated)


def submit_completion_with_proofs(client, params: Mapping[str, Any]) -> ExecResult:
    """Создаёт заявку и доказательства с проверкой отпечатка."""
    user_id = str(params.get("p_user_id") or d._resolve_actor(client, params) or "")
    achievement_id = _int(params.get("p_achievement_id"))
    if not user_id or achievement_id is None:
        d._fail("PROOF_REQUIRED", "22023")

    achievement = d._find_one(client, "achievements", [("id", achievement_id)])
    if achievement is None:
        d._fail("ACHIEVEMENT_NOT_FOUND", "23503")

    proofs = d._normalize_proofs(params.get("p_proofs"))
    comment = d._normalize_comment(params.get("p_comment"))
    if not proofs and not comment:
        d._fail("PROOF_REQUIRED", "22023")
    is_creator = str(achievement.get("creator_id") or "") == user_id
    if is_creator and not proofs:
        d._fail("PROOF_REQUIRED", "22023")

    existing = d._find_one(
        client,
        "achievement_completions",
        [("user_id", user_id), ("achievement_id", achievement_id)],
    )
    if existing is not None and existing.get("status") in {"approved", "pending"}:
        d._fail("ALREADY_COMPLETED", "23505")

    now = d._now_iso()
    payload = d._completion_payload(
        achievement_id=achievement_id,
        requested_harder_count=_int(params.get("p_harder_count")),
        proofs_visible=bool(params.get("p_proofs_visible")),
        comment=comment,
        proofs=proofs,
    )
    d._register_submission_fingerprint(
        client,
        submission_type="achievement",
        submitter_id=user_id,
        submission_id=d._row_id(existing, "id") or 0,
        attempt_no=(d._as_int(existing.get("submission_attempt"), 0) or 0) + 1,
        payload=payload,
    )

    created: list[tuple[str, Any]] = []
    try:
        completion = d._insert_row(
            client,
            "achievement_completions",
            {
                "achievement_id": achievement_id,
                "user_id": user_id,
                "status": "pending",
                "created_at": now,
                "requested_harder_count": _int(params.get("p_harder_count")),
                "proofs_visible": bool(params.get("p_proofs_visible")),
                "comment": comment,
                "submission_attempt": 1,
            },
        )
        created.append(("achievement_completions", completion.get("id")))
        for proof in proofs:
            item = d._insert_row(
                client,
                "proofs",
                {
                    "completion_id": completion.get("id"),
                    "storage_path": proof["storage_path"],
                    "proof_type": proof["proof_type"],
                    "description": proof["description"],
                    "content_hash": proof["content_hash"],
                    "created_at": now,
                },
            )
            created.append(("proofs", item.get("id")))
    except Exception:
        # Appwrite не имеет транзакций — компенсируем уже созданные записи.
        for table, row_id in reversed(created):
            if row_id is not None:
                d._delete_where(client, table, [("id", row_id)])
        raise
    return ExecResult([completion])
