"""Заявки на предварительный рейтинг топ-5.

Обычные пользовательские оценки живут в ``evaluations`` и не смешиваются с
решением модератора. Здесь — отдельный сценарий:

1. пользователь отправляет прохождение достижения и отмечает «заявка в топ-5»
   (запрашиваемое место + обоснование сложности); доказательство — proof
   самого прохождения, заявка привязана к нему через ``completion_id``;
2. модератор в общей очереди либо принимает прохождение «как сложное» (место
   1–6 выбирает сам, по умолчанию — запрошенное), либо принимает обычным
   образом, либо отказывает; связанные заявки закрываются тем же решением;
3. ``recompute`` ставит временную силу посередине между соседями выбранного
   места, а вьюха ``public.public_achievements`` показывает топ со звёздочкой.

Схема 027 всё ещё содержит таблицы экспертных приглашений, но приложение их не
использует: независимая экспертиза временно отключена. Статус ``expert_review``
распознаётся как legacy-состояние, чтобы ранее созданные заявки не зависли.
"""

from __future__ import annotations

import logging

import httpx
from fastapi import Request
from postgrest.exceptions import APIError

from app.database.errors import BACKEND_ERRORS
from app.services import auth as auth_service
from app.services.ranking import recompute
from app.services.submissions import (
    DUPLICATE_SUBMISSION_MESSAGE,
    is_duplicate_submission,
)

logger = logging.getLogger(__name__)

MODERATOR_ROLES = ("moderator", "admin")
MAX_POSITION = 5
PERMANENT_EVALUATIONS = 3
MAX_JUSTIFICATION = 4000
MAX_NOTE = 2000

ACTIVE_STATUSES = ("pending", "expert_review", "approved")
DECISION_STATUSES = ("approved", "rejected", "cancelled")
# Отменить ошибочное решение можно для любого статуса, где заявка ещё живёт.
REVOCABLE_STATUSES = ("pending", "expert_review", "approved", "rejected")


def _is_missing_schema(exc: APIError) -> bool:
    """Отличает отсутствие таблиц 027 от ошибки колонки или прав.

    PGRST204 (нет колонки) тоже упоминает таблицу и schema cache, поэтому
    такие ответы не считаем признаком неприменённой миграции.
    """
    code = str(getattr(exc, "code", "") or "").upper()
    text = f"{getattr(exc, 'message', '')} {getattr(exc, 'details', '')}".lower()
    if code == "PGRST205" or "pgrst205" in text:
        return True
    if code == "PGRST204" or "column" in text:
        return False
    mentions_schema = "top5_" in text or "achievement_temporary_ratings" in text
    return mentions_schema and any(
        marker in text
        for marker in ("could not find", "does not exist", "schema cache")
    )


TOP5_ERRORS = (
    *BACKEND_ERRORS,
    httpx.HTTPError,
    auth_service.SupabaseNotConfiguredError,
)

APPLICATION_SELECT = (
    "id,achievement_id,applicant_id,proposed_position,justification,"
    "evidence_url,evidence_note,status,decided_by,decided_at,decision_reason,"
    "converted_at,created_at,updated_at,"
    "achievement:achievements!top5_applications_achievement_id_fkey("
    "id,title,status,rank,evaluation_count,bt_rating,bt_strength,"
    "ranking_status,creator_id),"
    "applicant:profiles!top5_applications_applicant_id_fkey("
    "id,username,display_name,avatar_url)"
)
EVALUATION_SELECT = (
    "id,application_id,evaluator_id,evaluator_type,estimated_position,note,"
    "created_at,updated_at,"
    "evaluator:profiles!top5_evaluations_evaluator_id_fkey("
    "id,username,display_name)"
)
EVENT_SELECT = (
    "id,application_id,actor_id,event_type,payload,created_at,"
    "actor:profiles!top5_events_actor_id_fkey(id,username,display_name)"
)

DB_MESSAGES = {
    "ACHIEVEMENT_NOT_FOUND": "Достижение не найдено.",
    "ACHIEVEMENT_NOT_PUBLISHED": "Заявку можно подать только на опубликованное достижение.",
    "ALREADY_PERMANENT": (
        "У достижения уже три обычные оценки — оно в постоянном рейтинге."
    ),
    "ALREADY_IN_TOP5": "Достижение уже занимает постоянное место в топ-5.",
    "NOT_AUTHOR": "Заявку подаёт автор достижения или пользователь, отправивший прохождение.",
    "SELF_DECISION": "Нельзя принимать решение по собственной заявке.",
    "REASON_REQUIRED": "Укажите причину.",
    "TERMINAL_APPLICATION": "Заявка уже закрыта и не может быть изменена.",
    "SYSTEM_ONLY": "Этот переход выполняет система.",
    "AUTHOR_CANNOT_DECIDE": "Автор может только отозвать заявку.",
    "NOT_ALLOWED": "Недостаточно прав.",
}


class Top5Error(Exception):
    pass


def _client(request: Request):
    user = request.state.user
    client = auth_service.user_client_from_request(request)
    if user is None or client is None:
        raise Top5Error("Требуется вход в аккаунт.")
    return user, client


def _db_error(exc: Exception) -> Top5Error:
    text = f"{getattr(exc, 'message', '')} {exc}"
    if is_duplicate_submission(exc):
        return Top5Error(DUPLICATE_SUBMISSION_MESSAGE)
    for code, message in DB_MESSAGES.items():
        if code in text:
            return Top5Error(message)
    if "23505" in text or "duplicate key" in text.lower():
        return Top5Error("Такая запись уже существует.")
    return Top5Error("Не удалось сохранить изменения. Попробуйте ещё раз.")


def _record_event(
    client,
    application_id: int,
    actor_id,
    event_type: str,
    payload: dict | None = None,
) -> None:
    """Append-only журнал заявки: замена SQL-триггеров 027 в Appwrite."""
    try:
        client.table("top5_events").insert(
            {
                "application_id": int(application_id),
                "actor_id": actor_id,
                "event_type": event_type,
                "payload": payload or {},
            }
        ).execute()
    except TOP5_ERRORS:
        logger.warning(
            "top5 event %s for application %s not recorded",
            event_type,
            application_id,
            exc_info=True,
        )


def parse_position(raw: object, *, maximum: int = MAX_POSITION) -> int | None:
    value = str(raw or "").strip()
    if not value.isascii() or not value.isdigit():
        return None
    number = int(value)
    if number < 1 or number > maximum:
        return None
    return number


def _is_missing_completion_column(exc: APIError) -> bool:
    """Колонки completion_id ещё нет (деплой раньше миграции 031)."""
    code = str(getattr(exc, "code", "") or "").upper()
    text = f"{getattr(exc, 'message', '')} {getattr(exc, 'details', '')}".lower()
    return code == "PGRST204" or ("completion_id" in text and "column" in text)


def _achievement_row(client, achievement_id: int) -> dict | None:
    res = (
        client.table("achievements")
        .select(
            "id,title,creator_id,status,rank,evaluation_count,"
            "bt_rating,bt_strength,ranking_status"
        )
        .eq("id", achievement_id)
        .maybe_single()
        .execute()
    )
    if res is None:
        return None
    return res.data


def application_context(request: Request, achievement: dict) -> dict:
    """Карточка достижения: активная заявка и доступность чекбокса в форме.

    Заявку подаёт любой пользователь вместе с прохождением, поэтому проверка
    автора не нужна; видимость чужой заявки ограничивает RLS.

    Исключение — ещё не опубликованное достижение: заявку на него подаёт
    только автор, и только вместе с созданием достижения (миграция 034).
    """
    user = request.state.user
    context = {
        "can_claim": False,
        "my_application": None,
        "is_applicant": False,
    }
    if user is None:
        return context
    status = achievement.get("status")
    is_creator = str(achievement.get("creator_id")) == str(user.id)
    if status == "pending":
        if not is_creator:
            return context
    elif status != "published":
        return context
    else:
        if int(achievement.get("evaluation_count") or 0) >= PERMANENT_EVALUATIONS:
            return context
        # Эффективное место могло сдвинуться временной заявкой; ограничение
        # «уже в топ-5» относится только к постоянному месту.
        rank = achievement.get("permanent_rank", achievement.get("rank"))
        if rank is not None and int(rank) <= MAX_POSITION:
            return context

    client = auth_service.user_client_from_request(request)
    if client is None:
        return context
    try:
        res = (
            client.table("top5_applications")
            .select(
                "id,status,proposed_position,created_at,decision_reason,applicant_id"
            )
            .eq("achievement_id", achievement["id"])
            .in_("status", list(ACTIVE_STATUSES))
            .limit(1)
            .execute()
        )
    except APIError as exc:
        # До применения миграции 027 карточка достижения должна работать.
        if _is_missing_schema(exc):
            return context
        raise
    active = (res.data or [None])[0]
    context["my_application"] = active
    context["can_claim"] = active is None
    context["is_applicant"] = bool(
        active and str(active.get("applicant_id")) == str(user.id)
    )
    return context


def submit_application(
    request: Request,
    achievement_id: int,
    *,
    proposed_position: object,
    justification: str,
    completion_id: int,
) -> dict:
    """Заявка в топ-5, привязанная к прохождению пользователя.

    Доказательство — proof самого прохождения; отдельная ссылка не нужна
    (миграция 031 сделала evidence_url необязательным).

    Заявку подаёт владелец прохождения. Автор достижения вправе подать заявку
    вместе с созданием достижения, когда оно ещё не опубликовано
    (миграция 034): доказательство — его собственное прохождение верификации.
    """
    user, client = _client(request)
    position = parse_position(proposed_position)
    if position is None:
        raise Top5Error("Укажите место в топ-5 от 1 до 5.")
    justification = (justification or "").strip()
    if not justification:
        raise Top5Error("Обоснование обязательно.")
    if len(justification) > MAX_JUSTIFICATION:
        raise Top5Error("Обоснование слишком длинное.")

    achievement = _achievement_row(client, achievement_id)
    if achievement is None:
        raise Top5Error("Достижение не найдено.")
    status = achievement.get("status")
    if status == "pending":
        # Ещё не опубликованное достижение: заявку подаёт только автор —
        # вместе с созданием достижения (миграция 034).
        if str(achievement.get("creator_id")) != str(user.id):
            raise Top5Error(DB_MESSAGES["ACHIEVEMENT_NOT_PUBLISHED"])
    elif status != "published":
        raise Top5Error(DB_MESSAGES["ACHIEVEMENT_NOT_PUBLISHED"])
    if int(achievement.get("evaluation_count") or 0) >= PERMANENT_EVALUATIONS:
        raise Top5Error(DB_MESSAGES["ALREADY_PERMANENT"])
    rank = achievement.get("rank")
    if rank is not None and int(rank) <= MAX_POSITION:
        raise Top5Error(DB_MESSAGES["ALREADY_IN_TOP5"])

    completion = (
        client.table("achievement_completions")
        .select("id,user_id,achievement_id")
        .eq("id", completion_id)
        .maybe_single()
        .execute()
    )
    row = completion.data if completion is not None else None
    if (
        row is None
        or str(row.get("user_id")) != str(user.id)
        or int(row.get("achievement_id")) != int(achievement_id)
    ):
        raise Top5Error("Заявка подаётся вместе с вашим прохождением достижения.")

    try:
        active = (
            client.table("top5_applications")
            .select("id")
            .eq("achievement_id", achievement_id)
            .in_("status", list(ACTIVE_STATUSES))
            .limit(1)
            .execute()
        )
    except TOP5_ERRORS:
        active = None
    if active is not None and active.data:
        # Честное сообщение вместо ошибки уникального индекса.
        raise Top5Error("Заявка уже рассматривается.")

    try:
        res = (
            client.table("top5_applications")
            .insert(
                {
                    "achievement_id": achievement_id,
                    "applicant_id": user.id,
                    "proposed_position": position,
                    "justification": justification,
                    "completion_id": completion_id,
                }
            )
            .execute()
        )
    except TOP5_ERRORS as exc:
        if is_duplicate_submission(exc):
            raise Top5Error(DUPLICATE_SUBMISSION_MESSAGE) from exc
        # RLS скрывает чужую активную заявку: страховка — уникальный индекс.
        if "23505" in str(exc) or "duplicate" in str(exc).lower():
            raise Top5Error("Заявка уже рассматривается.") from exc
        if status == "pending" and "ACHIEVEMENT_NOT_PUBLISHED" in str(exc):
            # Не применена миграция 034: авторская заявка на ещё не
            # опубликованное достижение отклоняется базой.
            raise Top5Error(
                "Заявку на ещё не опубликованное достижение пока нельзя отправить."
            ) from exc
        raise _db_error(exc) from exc
    application = (res.data or [{}])[0]
    if application.get("id") is not None:
        _record_event(
            client,
            int(application["id"]),
            user.id,
            "submitted",
            {
                "status": application.get("status") or "pending",
                "proposed_position": position,
            },
        )
    return application


def claims_for_completions(client, completion_ids: list[int]) -> dict[int, dict]:
    """Активные заявки топ-5 по id прохождений (для общей очереди модерации).

    До миграции 031 колонки completion_id нет — заявки не привязаны и блок
    очереди работает по-старому, поэтому ошибка колонки даёт пустой словарь.
    """
    if not completion_ids:
        return {}
    try:
        res = (
            client.table("top5_applications")
            .select(
                "id,completion_id,achievement_id,applicant_id,"
                "proposed_position,justification,status"
            )
            .in_("completion_id", completion_ids)
            .in_("status", list(ACTIVE_STATUSES))
            .execute()
        )
    except APIError as exc:
        if _is_missing_schema(exc) or _is_missing_completion_column(exc):
            return {}
        raise
    return {
        int(row["completion_id"]): row
        for row in res.data or []
        if row.get("completion_id") is not None
    }


def claims_for_achievements(client, achievement_ids: list[int]) -> dict[int, dict]:
    """Активные заявки топ-5 по id достижений (очередь модерации).

    Нужна для карточки ожидающего достижения: автор может подать заявку в
    топ-5 вместе с созданием достижения, и модератор должен видеть
    запрошенное место до публикации.
    """
    if not achievement_ids:
        return {}
    try:
        res = (
            client.table("top5_applications")
            .select(
                "id,achievement_id,applicant_id,proposed_position,justification,status"
            )
            .in_("achievement_id", achievement_ids)
            .in_("status", list(ACTIVE_STATUSES))
            .execute()
        )
    except APIError as exc:
        if _is_missing_schema(exc):
            return {}
        raise
    return {
        int(row["achievement_id"]): row
        for row in res.data or []
        if row.get("achievement_id") is not None
    }


def active_claim_for_completion(client, completion_id: int) -> dict | None:
    try:
        res = (
            client.table("top5_applications")
            .select("id,applicant_id,proposed_position,status,achievement_id")
            .eq("completion_id", completion_id)
            .in_("status", list(ACTIVE_STATUSES))
            .limit(1)
            .execute()
        )
    except APIError as exc:
        if _is_missing_schema(exc) or _is_missing_completion_column(exc):
            return None
        raise
    return (res.data or [None])[0]


def close_claims_for_achievement(client, achievement_id: int, reason: str) -> None:
    """Закрывает незавершённые заявки скрытого достижения.

    Одобренные заявки не трогаем: их временные записи убирает
    apply_temporary_ratings (достижение больше не published).
    """
    try:
        active = _read_rows(
            client.table("top5_applications")
            .select("id,status")
            .eq("achievement_id", achievement_id)
            .in_("status", ["pending", "expert_review"])
        )
        (
            client.table("top5_applications")
            .update({"status": "cancelled", "decision_reason": reason})
            .eq("achievement_id", achievement_id)
            .in_("status", ["pending", "expert_review"])
            .execute()
        )
    except APIError as exc:
        if _is_missing_schema(exc):
            return
        raise
    for application in active:
        _record_event(
            client,
            int(application["id"]),
            None,
            "status_changed",
            {"from": application.get("status"), "to": "cancelled", "reason": reason},
        )


def cancel_application(request: Request, application_id: int) -> None:
    user, client = _client(request)
    previous = _read_row(
        client.table("top5_applications")
        .select("status,decision_reason")
        .eq("id", application_id)
        .maybe_single()
    )
    try:
        res = (
            client.table("top5_applications")
            .update({"status": "cancelled"})
            .eq("id", application_id)
            .eq("applicant_id", user.id)
            .in_("status", ["pending", "expert_review"])
            .execute()
        )
    except TOP5_ERRORS as exc:
        raise _db_error(exc) from exc
    if not res.data:
        raise Top5Error("Заявка не найдена или уже рассмотрена.")
    _record_event(
        client,
        application_id,
        user.id,
        "status_changed",
        {
            "from": (previous or {}).get("status"),
            "to": "cancelled",
            "reason": (previous or {}).get("decision_reason") or "",
        },
    )
    recompute.try_recompute_temporary_ratings()


def _read_rows(query) -> list[dict]:
    """Строки запроса или пусто, если миграция 027 ещё не применена."""
    try:
        res = query.execute()
    except APIError as exc:
        if _is_missing_schema(exc):
            logger.info("top5 schema is not applied yet; returning no rows")
            return []
        raise
    return res.data or []


def _read_row(query) -> dict | None:
    try:
        res = query.execute()
    except APIError as exc:
        if _is_missing_schema(exc):
            logger.info("top5 schema is not applied yet; returning no row")
            return None
        raise
    if res is None:
        return None
    return res.data


def list_my_applications(request: Request) -> list[dict]:
    user, client = _client(request)
    return _read_rows(
        client.table("top5_applications")
        .select(APPLICATION_SELECT)
        .eq("applicant_id", user.id)
        .order("created_at", desc=True)
        .limit(100)
    )


def get_application(request: Request, application_id: int) -> dict | None:
    _user, client = _client(request)
    return _read_row(
        client.table("top5_applications")
        .select(APPLICATION_SELECT)
        .eq("id", application_id)
        .maybe_single()
    )


def list_evaluations(request: Request, application_id: int) -> list[dict]:
    """Оценки модераторов по заявке.

    Независимая экспертиза отключена (2026-11-17): legacy-голоса с типом
    ``expert`` не показываются в карточке заявки — пересчёт их и так игнорирует.
    """
    _user, client = _client(request)
    rows = _read_rows(
        client.table("top5_evaluations")
        .select(EVALUATION_SELECT)
        .eq("application_id", application_id)
        .order("created_at")
    )
    return [row for row in rows if row.get("evaluator_type") != "expert"]


def list_events(request: Request, application_id: int) -> list[dict]:
    """Журнал заявки.

    События независимой экспертизы скрыты: экспертиза отключена, а в журнале
    не должно напоминать о несуществующем сценарии.
    """
    _user, client = _client(request)
    rows = _read_rows(
        client.table("top5_events")
        .select(EVENT_SELECT)
        .eq("application_id", application_id)
        .order("created_at")
    )
    return [
        row
        for row in rows
        if row.get("event_type") not in ("expert_invited", "expert_status_changed")
    ]


def application_bundle(request: Request, application_id: int) -> dict | None:
    application = get_application(request, application_id)
    if application is None:
        return None
    user = request.state.user
    is_moderator = user is not None and user.role in MODERATOR_ROLES
    evaluations = list_evaluations(request, application_id)
    events = list_events(request, application_id)
    my_evaluation = next(
        (row for row in evaluations if str(row.get("evaluator_id")) == str(user.id)),
        None,
    )
    is_applicant = user is not None and str(user.id) == str(
        application.get("applicant_id")
    )
    status = application.get("status")
    can_decide = bool(
        is_moderator and not is_applicant and status in REVOCABLE_STATUSES
    )
    # RLS отдаёт заявителю голоса только после решения; иначе счётчик
    # выглядел бы нулём и вводил в заблуждение.
    evaluations_hidden = bool(
        is_applicant and not is_moderator and status in ("pending", "expert_review")
    )
    return {
        "application": application,
        "evaluations": evaluations,
        "events": events,
        "my_evaluation": my_evaluation,
        "is_moderator": is_moderator,
        "can_decide": can_decide,
        "can_cancel": bool(is_applicant and status in ("pending", "expert_review")),
        "evaluations_hidden": evaluations_hidden,
        "is_applicant": is_applicant,
    }


def moderation_queue(request: Request) -> list[dict]:
    user, client = _client(request)
    if user.role not in MODERATOR_ROLES:
        raise Top5Error("Недостаточно прав.")
    res = (
        client.table("top5_applications")
        .select(APPLICATION_SELECT)
        .in_("status", list(ACTIVE_STATUSES))
        .order("created_at")
        .limit(100)
        .execute()
    )
    applications = res.data or []
    if not applications:
        return []
    ids = [row["id"] for row in applications]
    evals = (
        client.table("top5_evaluations")
        .select("application_id,evaluator_id,evaluator_type")
        .in_("application_id", ids)
        .execute()
    )
    eval_rows: dict[int, list[dict]] = {}
    for row in evals.data or []:
        if row.get("evaluator_type") != "moderator":
            continue
        eval_rows.setdefault(int(row["application_id"]), []).append(row)
    for application in applications:
        votes = eval_rows.get(int(application["id"]), [])
        application["evaluation_count"] = len(votes)
    return _legacy_applications(client, applications)


def _legacy_applications(client, applications: list[dict]) -> list[dict]:
    """Заявки для отдельного блока очереди: только без pending-прохождения.

    Новые заявки привязаны к прохождению (completion_id) и рассматриваются в
    общем списке; здесь остаются старые и заявки уже одобренных прохождений.
    До миграции 031 привязки нет — все заявки считаются legacy.
    """
    ids = [int(row["id"]) for row in applications]
    try:
        links = (
            client.table("top5_applications")
            .select("id,completion_id")
            .in_("id", ids)
            .execute()
        )
    except APIError as exc:
        if _is_missing_schema(exc) or _is_missing_completion_column(exc):
            return applications
        raise
    completion_by_id = {
        int(row["id"]): row.get("completion_id") for row in links.data or []
    }
    completion_ids = [
        int(value) for value in completion_by_id.values() if value is not None
    ]
    statuses: dict[int, str] = {}
    if completion_ids:
        cres = (
            client.table("achievement_completions")
            .select("id,status")
            .in_("id", completion_ids)
            .execute()
        )
        statuses = {int(row["id"]): row["status"] for row in cres.data or []}
    legacy = []
    for application in applications:
        completion_id = completion_by_id.get(int(application["id"]))
        if completion_id is None or statuses.get(int(completion_id)) != "pending":
            legacy.append(application)
    return legacy


def try_moderation_queue(request: Request) -> list[dict]:
    """Очередь топ-5 для страницы модерации.

    До применения миграции 027 таблиц нет; остальная модерация должна
    продолжать работать, поэтому отсутствие схемы даёт пустой список.
    """
    try:
        return moderation_queue(request)
    except Top5Error:
        # Нет user-JWT клиента (офлайн-тесты, битая сессия): остальная
        # очередь модерации не должна падать из-за одного блока.
        logger.info("top5 queue unavailable without user client")
        return []
    except APIError as exc:
        if _is_missing_schema(exc):
            logger.info("top5 schema is not applied yet; queue is empty")
            return []
        raise


def decide_application(
    request: Request,
    application_id: int,
    *,
    decision: str,
    reason: str = "",
    estimated_position: object = "",
) -> None:
    user, client = _client(request)
    if user.role not in MODERATOR_ROLES:
        raise Top5Error("Недостаточно прав.")
    if decision not in DECISION_STATUSES:
        raise Top5Error("Недопустимое решение.")
    reason = (reason or "").strip()
    if decision == "rejected" and not reason:
        raise Top5Error(DB_MESSAGES["REASON_REQUIRED"])
    if len(reason) > MAX_NOTE:
        raise Top5Error("Причина слишком длинная.")

    application = get_application(request, application_id)
    if application is None:
        raise Top5Error("Заявка не найдена.")
    if str(application.get("applicant_id")) == str(user.id) and decision != "cancelled":
        raise Top5Error(DB_MESSAGES["SELF_DECISION"])

    position = None
    raw_position = str(estimated_position or "").strip()
    if raw_position:
        position = parse_position(raw_position, maximum=MAX_POSITION + 1)
        if position is None:
            raise Top5Error("Оценка места — от 1 до 6.")

    try:
        res = (
            client.table("top5_applications")
            .update({"status": decision, "decision_reason": reason})
            .eq("id", application_id)
            .execute()
        )
    except TOP5_ERRORS as exc:
        raise _db_error(exc) from exc
    if not res.data:
        raise Top5Error("Заявка не найдена.")

    _record_event(
        client,
        application_id,
        user.id,
        "status_changed" if application.get("status") != decision else "reason_changed",
        (
            {"from": application.get("status"), "to": decision, "reason": reason}
            if application.get("status") != decision
            else {"reason": reason}
        ),
    )

    if position is not None and decision == "approved":
        try:
            _save_evaluation(
                client,
                user,
                application,
                position,
                "Место назначено модератором",
            )
        except TOP5_ERRORS:
            # Решение уже сохранено; голос модератора — дополнительный вклад.
            logger.warning(
                "Moderator evaluation for application %s failed",
                application_id,
                exc_info=True,
            )

    recompute.try_recompute_temporary_ratings()


def _evaluation_type(client, application_id: int, user_id) -> str:
    """Сохраняет тип уже записанной оценки.

    Триггер 027 запрещает менять тип и автора оценки. Если у модератора есть
    историческая запись с типом ``expert``, при повторном сохранении места
    оставляем исходный тип и обновляем только позицию.
    """
    res = (
        client.table("top5_evaluations")
        .select("evaluator_type")
        .eq("application_id", application_id)
        .eq("evaluator_id", user_id)
        .maybe_single()
        .execute()
    )
    if res is not None and res.data:
        return res.data["evaluator_type"]
    return ""


def _save_evaluation(
    client,
    user,
    application: dict,
    position: int,
    note: str,
) -> None:
    application_id = int(application["id"])
    stored_type = _evaluation_type(client, application_id, user.id)
    evaluator_type = stored_type or "moderator"
    client.table("top5_evaluations").upsert(
        {
            "application_id": application_id,
            "evaluator_id": user.id,
            "evaluator_type": evaluator_type,
            "estimated_position": position,
            "note": note[:MAX_NOTE],
        },
        on_conflict="application_id,evaluator_id",
    ).execute()
    _record_event(
        client,
        application_id,
        user.id,
        "evaluation_updated" if stored_type else "evaluation_recorded",
        {
            "evaluator_id": user.id,
            "evaluator_type": evaluator_type,
            "estimated_position": position,
        },
    )
