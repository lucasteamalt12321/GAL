"""RPC прохождений: отправка заявки, отпечатки, списки завершивших."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.database.results import ExecResult
from app.services.rpc import runtime as d


def _int(value: Any) -> int | None:
    return d._as_int(value)


def _visible_proofs(
    client, completion: Mapping[str, Any], actor: str | None
) -> list[dict]:
    """Повторяет правило видимости доказательств из миграции 035.

    Скрытые доказательства не отдаются никому, кроме владельца заявки и
    модератора. Ссылки (``link``) публичны, как и в SQL-версии.
    """
    user_id = str(completion.get("user_id") or "")
    privileged = d._is_privileged(client)
    visible = bool(completion.get("proofs_visible")) or privileged
    if actor is not None and actor == user_id:
        visible = True
    if not visible:
        return []
    rows = d._select_rows(
        client, "proofs", filters=[("completion_id", completion.get("id"))]
    )
    proofs = []
    for proof in rows:
        if proof.get("proof_type") != "link" and not str(
            proof.get("storage_path") or ""
        ).startswith(f"{user_id}/"):
            continue
        proofs.append(
            {
                "id": proof.get("id"),
                "proof_type": proof.get("proof_type"),
                "description": proof.get("description"),
                "storage_path": proof.get("storage_path"),
                "created_at": proof.get("created_at"),
            }
        )
    proofs.sort(key=lambda p: (str(p.get("created_at") or ""), p.get("id") or 0))
    return proofs


def achievement_completers(client, params: Mapping[str, Any]) -> ExecResult:
    achievement_id = _int(params.get("p_achievement_id"))
    if achievement_id is None:
        return ExecResult([])
    achievement = d._find_one(
        client,
        "achievements",
        [("id", achievement_id), ("status", "published")],
    )
    if achievement is None:
        return ExecResult([])
    actor = d._resolve_actor(client, params)
    completions = d._select_rows(
        client,
        "achievement_completions",
        filters=[("achievement_id", achievement_id), ("status", "approved")],
    )
    out: list[dict] = []
    for completion in completions:
        user_id = str(completion.get("user_id") or "")
        if not user_id:
            continue
        profile = d._find_one(client, "profiles", [("id", user_id)])
        if profile is None:
            continue
        proofs = _visible_proofs(client, completion, actor)
        out.append(
            {
                "user_id": profile.get("id") or user_id,
                "username": profile.get("username"),
                "display_name": profile.get("display_name"),
                "avatar_url": profile.get("avatar_url"),
                "approved_at": completion.get("approved_at"),
                "proofs": proofs,
                "comment": completion.get("comment") if proofs else None,
            }
        )
    out.sort(
        key=lambda row: (
            row.get("approved_at") is None,
            str(row.get("approved_at") or ""),
            str(row.get("username") or ""),
        )
    )
    return ExecResult(out[:500])


def user_completed_achievements(client, params: Mapping[str, Any]) -> ExecResult:
    user_id = str(params.get("p_user_id") or "")
    if not user_id:
        return ExecResult([])
    actor = d._resolve_actor(client, params)
    completions = d._select_rows(
        client,
        "achievement_completions",
        filters=[("user_id", user_id), ("status", "approved")],
    )
    if not completions:
        return ExecResult([])

    achievement_ids = [
        d._as_int(row.get("achievement_id"))
        for row in completions
        if d._as_int(row.get("achievement_id")) is not None
    ]
    if not achievement_ids:
        return ExecResult([])
    view_rows = d._rows(
        client.table("public_achievements")
        .select(
            "id,title,rank,permanent_rank,ranking_status,bt_rating,bt_strength,"
            "evaluation_count,category_id,is_temporary"
        )
        .in_("id", achievement_ids)
        .execute()
    )
    achievements = {d._as_int(row.get("id")): row for row in view_rows}
    categories: dict[Any, dict] = {}
    category_ids = {
        row.get("category_id")
        for row in achievements.values()
        if row.get("category_id") is not None
    }
    if category_ids:
        categories = {
            row.get("id"): row
            for row in d._select_rows(client, "categories", filters=[])
            if row.get("id") in category_ids
        }

    out: list[dict] = []
    for completion in completions:
        achievement_id = d._as_int(completion.get("achievement_id"))
        achievement = achievements.get(achievement_id)
        if achievement is None:
            continue
        category = categories.get(achievement.get("category_id")) or {}
        proofs = _visible_proofs(client, completion, actor)
        out.append(
            {
                "achievement_id": achievement_id,
                "title": achievement.get("title"),
                "rank": achievement.get("rank"),
                "permanent_rank": achievement.get("permanent_rank"),
                "ranking_status": achievement.get("ranking_status"),
                "bt_rating": achievement.get("bt_rating"),
                "bt_strength": achievement.get("bt_strength"),
                "evaluation_count": achievement.get("evaluation_count"),
                "category_name": category.get("name"),
                "category_slug": category.get("slug"),
                "approved_at": completion.get("approved_at"),
                "proofs": proofs,
                "is_temporary": achievement.get("is_temporary"),
                "comment": completion.get("comment") if proofs else None,
            }
        )
    out.sort(
        key=lambda row: (
            row.get("rank") is None,
            row.get("rank") or 0,
            str(row.get("approved_at") or ""),
        )
    )
    return ExecResult(out[:500])


def refresh_legacy_submission_fingerprints(
    client, params: Mapping[str, Any]
) -> ExecResult:
    updated = 0
    for table, submission_type in (
        ("achievement_completions", "completion"),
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
    """Создаёт или переоткрывает заявку и доказательства (миграция 039)."""
    user_id = str(params.get("p_user_id") or d._resolve_actor(client, params) or "")
    achievement_id = _int(params.get("p_achievement_id"))
    if not user_id or achievement_id is None:
        d._fail("SUBMISSION_FIELDS_REQUIRED", "22023")

    proofs = d._normalize_proofs(params.get("p_proofs"))
    comment = d._normalize_comment(params.get("p_comment"))
    if not proofs and not d._has_comment(params.get("p_comment")):
        d._fail("PROOF_REQUIRED", "22023")

    achievement = d._find_one(client, "achievements", [("id", achievement_id)])
    if achievement is None:
        d._fail("ACHIEVEMENT_NOT_FOUND", "23503")
    is_creator = str(achievement.get("creator_id") or "") == user_id
    if achievement.get("status") != "published" and not (
        achievement.get("status") == "pending" and is_creator
    ):
        d._fail("NOT_ALLOWED", "42501")
    # Автор своего достижения публикует его только с файлом/ссылкой: правило
    # enforce_creator_proof_on_publish держится на непустом прохождении автора.
    if is_creator and not proofs:
        d._fail("PROOF_REQUIRED", "22023")

    existing = d._find_one(
        client,
        "achievement_completions",
        [("user_id", user_id), ("achievement_id", achievement_id)],
    )
    if existing is not None:
        status = existing.get("status")
        has_proofs = bool(
            d._select_rows(
                client,
                "proofs",
                filters=[("completion_id", existing.get("id"))],
                limit=1,
            )
        )
        if status == "rejected" or (status == "pending" and not has_proofs):
            pass
        else:
            d._fail("ALREADY_COMPLETED", "23505")

    attempt = (d._as_int((existing or {}).get("submission_attempt"), 0) or 0) + 1
    payload = d._completion_payload(
        achievement_id=achievement_id,
        requested_harder_count=_int(params.get("p_harder_count")),
        proofs_visible=bool(params.get("p_proofs_visible")),
        comment=comment,
        proofs=proofs,
    )

    now = d._now_iso()
    created_completion = False
    if existing is None:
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
                "submission_attempt": 0,
            },
        )
        completion_id = d._row_id(completion, "id")
        created_completion = True
    else:
        completion_id = d._row_id(existing, "id")

    try:
        d._register_submission_fingerprint(
            client,
            submission_type="completion",
            submitter_id=user_id,
            submission_id=completion_id or 0,
            attempt_no=attempt,
            payload=payload,
        )
    except Exception:
        if created_completion and completion_id is not None:
            d._delete_where(client, "achievement_completions", [("id", completion_id)])
        raise

    requested = _int(params.get("p_harder_count"))
    update: dict[str, Any] = {
        "status": "pending",
        "approved_at": None,
        "proofs_visible": bool(params.get("p_proofs_visible")),
        "comment": comment,
        "submission_attempt": attempt,
    }
    if requested is not None:
        update["requested_harder_count"] = requested

    d._update_row(client, "achievement_completions", "id", completion_id, update)
    d._delete_where(client, "proofs", [("completion_id", completion_id)])
    for proof in proofs:
        d._insert_row(
            client,
            "proofs",
            {
                "completion_id": completion_id,
                "storage_path": proof["storage_path"],
                "proof_type": proof["proof_type"],
                "description": proof["description"],
                "content_hash": proof["content_hash"],
                "created_at": now,
            },
        )
    return ExecResult([{"completion_id": completion_id, "attempt_no": attempt}])
