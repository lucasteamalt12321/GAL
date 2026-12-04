# Tech Context — GAL

## Стек

| Компонент    | Технология                          |
|--------------|-------------------------------------|
| Backend      | Python 3.12+, FastAPI               |
| Frontend     | Jinja2 (SSR) + минимальный JS/CSS   |
| База данных  | Supabase PostgreSQL                 |
| Auth         | Supabase Auth (email + password)    |
| Storage      | Supabase Storage (proofs)           |
| Деплой       | Vercel (основной) + Appwrite Function `gal-mirror` (зеркало) |
| Линтеры     | ruff, deslop-please (архитектура Python) |
| Пакеты       | pip (requirements.txt)              |

## Зависимости

```text
fastapi
uvicorn[standard]
jinja2
pydantic-settings
supabase
httpx
python-multipart
```

Тестовые: `pytest`, `ruff==0.17.4`. Bradley–Terry реализован на чистом Python
(без numpy/scipy): `app/services/ranking/model.py`.

## Доступ к БД (решение, D1)

- Пользовательские операции: клиент `supabase` (PostgREST) с anon key + user JWT — RLS применяется.
- Привилегированные серверные операции (модерация, BT-пересчёт) — service role.
- После 036 service role обязателен и для отправки прохождения: RPC `submit_completion_with_proofs`, чтение stale-заявок service-ролью и подписи/publish-пути proofs. Прямой INSERT в `achievement_completions`/`proofs` у `authenticated` отозван. При отсутствии service-ключа — fail-fast, legacy-путь оставлен только для БД без 036 (`PGRST202`/`42P01`); если таблица есть, а RPC нет — сообщение о ожидающей миграции.
- Пересчёт рангов транзакционный: SQL-функции `submit_evaluation` / `apply_bt_ratings`.

## Переменные окружения

```text
SUPABASE_URL=
SUPABASE_ANON_KEY=
SUPABASE_SERVICE_ROLE_KEY=   # только backend
SUPABASE_JWT_SECRET=         # при необходимости
SUPABASE_ACCESS_TOKEN=       # Management API: миграции/e2e
APP_ENV=production           # CSRF + Secure cookies
APP_URL=                     # ссылка сброса пароля
SUPABASE_TIMEOUT_SECONDS=6   # таймаут PostgREST
DISPLAY_UTC_OFFSET_HOURS=3   # даты в UI
BT_BOOTSTRAP_REPLICATES=200  # бутстрэп SE/CI; 0 отключает
BT_BOOTSTRAP_SEED=20260101   # детерминизм бутстрэпа
LTHUB_OAUTH_ENABLED=true     # кнопка «Войти через LTHub»
LTHUB_CLIENT_ID=gal          # публичный PKCE-клиент
LTHUB_AUTHORIZE_URL=https://lthub.vercel.app/oauth/authorize
LTHUB_TOKEN_URL=https://lthub.vercel.app/oauth/token
LTHUB_USERINFO_URL=https://lthub.vercel.app/oauth/userinfo
APPWRITE_ENDPOINT=https://aw2.ravva.su/v1
APPWRITE_PROJECT_ID=6b019993003c1f1df715
APPWRITE_API_KEY=             # ключ проекта из .env.local, в функцию НЕ передаётся
APPWRITE_TOKEN=               # тот же ключ для CLI (appwrite client --key)
MIRROR_BASE_URL=              # база для ссылок зеркала; сейчас Vercel, после D21 — gal.ravva.su
LTHUB_REDIRECT_URI=           # пусто = APP_URL + /auth/lthub/callback
LTHUB_API_BASE_URL=           # база API LTHub для проверки пароля (по умолчанию https://lthub.vercel.app)
LTHUB_LOGIN_URL=              # пусто = LTHUB_API_BASE_URL + /api/auth/login
LTHUB_PASSWORD_CHECK_ENABLED=true  # принимать пароль LTHub-аккаунта в GAL
LTHUB_REQUEST_TIMEOUT_SECONDS=6    # таймаут запроса к LTHub
OAUTH_PROVIDER_ENABLED=true   # GAL как OAuth-провайдер для LTHub
OAUTH_LTHUB_CLIENT_ID=lthub   # публичный PKCE-клиент LTHub
OAUTH_LTHUB_REDIRECT_URIS=    # доп. redirect URI через запятую (прод/localhost уже по умолчанию)
```

`.env.example` содержит шаблон; `.env` не коммитится.

## Инструменты доступа к БД (2026-11-24)

- **Supabase CLI v3.3.0** установлен глобально (`npm i -g supabase`, `C:\Users\admin\AppData\Roaming\npm\supabase.ps1`). `supabase login` вне TTY требует `--token` (PAT) или `SUPABASE_ACCESS_TOKEN`; удалённые `db query`/`db push`/`db dump` дополнительно требуют пароль БД (либо `supabase link`). На этой машине PAT и пароль БД отсутствуют — CLI пока не привязан к проекту.
- **Management API** (`scripts/apply_migrations.py`) использует `SUPABASE_URL` + `SUPABASE_ACCESS_TOKEN` из локального `.env`; секреты не выводятся и не коммитятся. Этим путём применены 036, 038 и 039 (успешный ответ — HTTP 201).
- **Рабочий обход (использован 2026-11-24):** SQL Editor дашборда Supabase (`https://supabase.com/dashboard/project/<ref>/sql`) — выполнять DDL вручную из файлов `migrations/`. Дашборд сам показывает диалог «Potential issue detected» для разрушительных операций; для отката-валидации скрипт оборачивается в `begin; … rollback;`.
- **curl вместо httpx для прод-операций (проверено 2026-11-27).** Из этой машины `httpx` (и браузерный стек) к `wiwyitafoprxmlyndkwe.supabase.co` и `gal-inky.vercel.app` рвёт соединение на любом запросе с телом: загрузка в Storage висит ~19.4 с и даёт `Recv failure: Connection was reset`, GET при этом проходят за 0.4–0.6 с, а admin-эндпоинты GoTrue не отвечают вовсе. `curl.exe` (Schannel) теми же ключами грузит PNG 311 959 Б в `proofs` за 1.05 с (HTTP 200) и отдаёт страницы Vercel за 2.6 с. Практика: загрузка доказательств, RPC и проверки живых страниц — через `subprocess` + curl; SQL-сверки — через Management API. Для `httpx` дополнительно помогает `trust_env=False` (системный `NO_PROXY` с записью `[::1]` иначе ломает разбор URL).

## Vercel

- `vercel.json` — routing ASGI на `app.main:app`.
- Serverless функции; статистика не хранится локально.
- Переменные окружения задаются в Vercel dashboard.

## Appwrite (self-hosted, D20/D21)

- Endpoint `https://aw2.ravva.su/v1`, проект `6b019993003c1f1df715` «Global achievements list» (владелец — классный руководитель); доступ только по API-ключу, консоль владельца не использовалась. Сервер 2.7.4, CLI 28.14.0, конфиг `appwrite.config.json`.
- Function `gal-mirror`: python-3.12, entrypoint `main.py`, execute.any, timeout 60, активный deployment `6b12ec33be69bf321897` (2026-12-04, Appwrite-бэкенд). Прежние активные: `6b110abca16fc3de519c` (2026-12-02), `6b0da5ea905a52bc06da` (2026-11-30, Vercel-fallback), `6b0d95563aa76af92aa9` (fallback), `6b0d8eca5950c9c6d16e` (D32), `6b0c16983c4281e0094c` (2026-11-29), `6b0aaef0b433f12002ba` (2026-11-28). `appwrite/functions/gal-mirror/main.py` — ASGI-адаптер на `httpx.ASGITransport` к тому же `app.main:app`; open-runtimes импортирует entrypoint как `function.main`, поэтому каталог адаптера добавляется в `sys.path`. До импорта `app.main` адаптер задаёт `SUPABASE_TIMEOUT_SECONDS=2.0`: внешний прокси aw2 обрывает ответы дольше ~5 с. Клиенты Supabase создаются через `new_supabase_httpx_client()` с `http2=False`; сбои lookup/5xx/429 теперь не маскируются под неверный пароль.
- Сборка: `python scripts/build_appwrite_mirror.py` → `appwrite/build/gal-mirror/` (в `.gitignore`); деплой через `appwrite functions create-deployment … --activate`. Зависимости функции без `uvicorn`. Перед деплоем использовался изолированный снимок зафиксированного HEAD с патчем.
- Переменные функции: `DATABASE_BACKEND=appwrite`, `AUTH_BACKEND=appwrite`, `APPWRITE_ENDPOINT`, `APPWRITE_PROJECT_ID`, `APPWRITE_DATABASE_ID=gal`, `APPWRITE_STORAGE_BUCKET_ID=proofs`, `APPWRITE_API_KEY` (секрет), `SUPABASE_*` (секреты, для отката), `SUPABASE_TIMEOUT_SECONDS=2.0`, `APP_ENV=production`, `APP_URL`/`MIRROR_BASE_URL` = `https://gal.ravva.su`, `LTHUB_TIMING_LOG` = true. После cutover 2026-12-04 рабочая БД/Auth/Storage — Appwrite; Supabase остаётся резервом, откат — смена двух флагов на `supabase`. Пробная `SUPABASE_BATCH_POSTGREST=1` создавалась 2026-11-28 и тогда же удалена: батчинг не срабатывает на `.range(...)` в `list_achievements()` и ухудшал `/achievements` до ~8 с + 503.
- Публичный домен `gal.ravva.su` подключён proxy rule `6b02d026bc09176f991b` к `gal-mirror`; DNS `CNAME sites.aw2.ravva.su`, статус правила `verified`. В Appwrite 2.7 отдельного `/v1/functions/{id}/domains` нет (404), используются proxy rules. D21 остаётся `in_progress`: внешний таймаут ингреса ~5 с требует доступа к инфраструктуре aw2. `site_url` и `uri_allow_list` Supabase Auth настроены 2026-11-27; `uri_allow_list` должен быть запятой-разделённым списком glob-паттернов — JSON-массив ломает GoTrue.

## Supabase (проект создан: `wiwyitafoprxmlyndkwe`)

- Миграции SQL в `migrations/`:
  - `001_init.sql` — таблицы;
  - `002_rls.sql` — RLS policies;
  - `003_fix_handle_new_user.sql` — `handle_new_user` → `security definer`;
  - `004_storage_proofs.sql` — bucket `proofs` (private, 50 МБ) + политики `storage.objects`;
  - `005`–`012` — движок оценок, хардинг, integrity, lock, revoke internal execute;
  - `013_ui_features_and_hardening.sql` — soft-delete своих pending, приватность proofs, авторство истории модерации, deferred trigger «публикация только с approved proof создателя», постраничный `player_leaderboard_page`;
  - `014_bradley_terry.sql` — `bt_strength/bt_rating/bt_comparisons`, guard, ранжирование по BT, RPC `apply_bt_ratings(jsonb)` для `service_role`;
  - `025_bt_uncertainty.sql` — `bt_rating_se/bt_rating_ci_low/bt_rating_ci_high`, guard новых полей, расширенный `apply_bt_ratings(jsonb)`. **Применена к проду 2026-11-14** (HTTP 201); значения появятся после пересчёта BT;
  - `015_external_identities.sql` — привязка LTHub identity к профилю (RLS, только `service_role`);
  - `016_completion_review_visibility.sql` — автор видит причину отклонения заявки;
  - `017_completion_difficulty.sql` — `requested_harder_count` + RPC `apply_completion_evaluation`;
  - `018_auto_first_evaluation.sql` — авто-якорь первой approved-заявки + backfill;
  - `019_live_evaluations.sql` — снятие lock, новые оценки после ranked, пересчёт топ;
  - `020_creation_requires_evaluation.sql` — RLS-запрет создания достижения без оценки опубликованного;
  - `021_oauth_provider.sql` — GAL как OAuth 2.0 provider (коды, токены, PKCE; клиенты — статический реестр в коде, таблицы `oauth_clients` нет; только `service_role`);
  - `022_restore_ranking_and_proof_scheme.sql` — канонический пересчёт рангов (BT + двухфазный bump), порог 2, защита ссылок-доказательств (`proofs_link_scheme`). **Применена к проду 2026-11-11** (HTTP 201): функции `submit_evaluation`/`apply_completion_evaluation` теперь `>= 2`, CHECK ссылок `NOT VALID` (нарушающих строк 0).
  - `023_public_completions.sql` — публичные RPC `achievement_completers(bigint)` и `user_completed_achievements(uuid)` для списков прошедших (approved + published, только поля профиля). **Применена к проду 2026-11-11** (HTTP 201), проверена на живых данных.
  - `024_backfill_ranked_threshold.sql` — backfill достижений с 2 оценками, оставшихся `unknown` до снижения порога; промоут в `ranked` с разными `rank` (защита уникального индекса) и `recompute_ranks_internal()`. **Применена к проду 2026-11-11** (HTTP 201).
  - `026_public_completion_proofs.sql` — RPC `achievement_completers`/`user_completed_achievements` дополнительно возвращают `proofs` (id, тип, описание, storage_path, дата) для approved-прохождений опубликованных достижений. **Применена к проду 2026-11-14** (HTTP 201).
  - `027_top5_temporary_rating.sql` — предварительный топ-5: таблицы `top5_applications`, `top5_evaluations`, `top5_expert_requests`, `top5_events`, `achievement_temporary_ratings`, enum-типы, RLS, guard/триггеры (независимость голосов, запрет самоодобрения, один голос эксперта), RPC заявок/решений и `apply_temporary_ratings(jsonb)` (service role), вьюха `public.public_achievements` с `permanent_rank`/`display_rank`/`is_temporary`/`in_leaderboard`. **Применена к проду 2026-11-14** (HTTP 201) после проверки в `BEGIN/ROLLBACK`; live-проверка в откатываемой транзакции подтвердила временную позицию `#1*` и `permanent_rank = null` для одобренной заявки. С 2026-11-17 приложение не использует экспертные приглашения: место в топ-5 выставляется вручную модератором, таблицы `top5_expert_requests` оставлены для совместимости.
  - `028_proof_visibility.sql` — `achievement_completions.proofs_visible boolean not null default true`, триггер `achievement_completions_creator_visibility` (верификация создателя всегда видима) и обновлённые `achievement_completers`/`user_completed_achievements`, которые отдают proofs только при `proofs_visible` либо владельцу/модератору. **Применена к проду 2026-11-15** (HTTP 201); все существующие прохождения остались видимыми (`default true`). Код сохраняет обратную совместимость при откате к версии без колонки.
  - `029_submit_evaluation_position_clamp.sql` — `submit_evaluation` зажимает позицию по `count(*)` других оценок пользователя вместо `max(position)` (нет «дыры» при редактировании не-последней оценки); инварианты 022 сохранены. **Применена к проду 2026-11-17** (валидация `BEGIN/ROLLBACK`, HTTP 201, postflight чистый).
  - `030_top5_apply_upsert.sql` — `apply_temporary_ratings` делает адресное удаление не-eligible строк + `on conflict (achievement_id) do update` вместо очистки всего кэша (stale payload не стирает свежие строки одобренных заявок); advisory lock и service-role-check сохранены. **Применена к проду 2026-11-17** (валидация `BEGIN/ROLLBACK`, HTTP 201, postflight чистый).
  - `031_top5_completion_claims.sql` — заявка в топ-5 вместе с прохождением (D18): `top5_applications.completion_id` (FK `on delete set null`) + partial index, `evidence_url` nullable (CHECK null/пусто/http(s)), guard INSERT для автора ИЛИ владельца прохождения, обновлённая RLS-insert политика, backfill старых активных заявок по approved-прохождению автора. **Применена к проду 2026-11-17** (валидация `BEGIN/ROLLBACK`, HTTP 201, postflight чистый); live-проверка в откатываемой транзакции: заявка от владельца прохождения (не автора) создаётся со статусом `pending`, без `completion_id` от не-автора — `NOT_AUTHOR`. Код сохраняет мягкую деградацию по `PGRST204` (`_is_missing_completion_column`) на случай отката схемы.
   - `032_content_refactor.sql` — только контент категорий/текстов под школьную аудиторию; **применена к проду 2026-11-17**.
   - `033_lthub_password.sql` — `external_identities.lthub_login`/`password_synced` для пароля LTHub-аккаунта; **применена к проду 2026-11-23**.
   - `034_creator_top5_claim.sql` — авторская заявка в топ-5 на своём `pending`-достижении (guard/RLS); **применена к проду 2026-11-24**.
   - `035_completion_comment.sql` — `achievement_completions.comment` (≤2000), RPC `set_completion_comment`/`remove_completion_proofs`, публичные RPC с `comment`; **применена к проду 2026-11-24**.
   - `036_submission_fingerprints.sql` — D25: реестр отпечатков, `proofs.content_hash`, `submission_attempt`, service-role RPC `submit_completion_with_proofs`, backfill и отзыв client-side INSERT/EXECUTE. **Применена к проде 2026-11-26** (перед применением — `scripts/backfill_proof_hashes.py` и `refresh_legacy_submission_fingerprints()`).
   - `038_proof_description_not_null.sql` — описание доказательства сохраняется пустой строкой вместо NULL (D27); **применена к проде 2026-11-26**.
   - `039_submission_content_rule.sql` — D28: `submit_completion_with_proofs` отклоняет пустой набор proof'ов, если в сохраняемых первых 2000 символах `p_comment` нет непробельного текста (заявка принимается с файлом, ссылкой ИЛИ комментарием). Переопределяется только функция; схема, RLS и гранты не меняются. **Применена к проду 2026-11-27** через Management API (HTTP 201) после `BEGIN/ROLLBACK`-валидации. Postflight: новый MD5 функции `088ebdb67fee3cf6b5c1d9dd963cced0`, `has_comment_rule=true`, `has_trimmed_comment_rule=true`, `has_description_fix=true`, EXECUTE только у `service_role`, RLS и creator-trigger включены; behavior-smoke в откате подтвердил отказ пустой/whitespace-only заявки, приём comment-only и блокировку точного повтора. Тестовых строк и отпечатков не осталось. Код D28 ещё не закоммичен и не задеплоен.
   - `040_player_search.sql` — D29: RPC поиска и пагинации игроков; **подготовлена, не применялась к проду**.
   - `041_player_score_bt_rating.sql` — D30: internal-агрегат очков по глобальному максимуму BT-рейтинга и совместимые legacy/page/search RPC; **подготовлена, не применялась к проду**.
- Storage bucket `proofs` — приватный; файлы по пути `{user_id}/{achievement_id}/{uuid}-{file}`; доступ по signed URL (TTL 3600), RLS на `storage.objects`.
- Миграции применяются через Management API: `POST https://api.supabase.com/v1/projects/{ref}/database/query` с `Authorization: Bearer <PAT>` (успех = 201), т.к. `psql`/supabase CLI недоступны.
- API supabase-py 2.31: auth = `supabase_auth.SyncGoTrueClient` (`SyncClient`/`SyncSupabaseAuthClient` — импорт падает); Storage = `client.storage.from_("proofs")` (`storage3._sync.file_api.SyncBucketProxy`, `upload(path, bytes, FileOptions)`, `create_signed_url(path, expires_in)` → dict с `signedURL`/`signedUrl`, `remove`, `list`); исключения `storage3.exceptions.StorageException`/`StorageApiError`.
- `FileOptions.upsert` передавать булевым (строка `"false"` трактуется storage3 как truthy → ставит `x-upsert`).
- `set_session(access, refresh)` эмитит `TOKEN_REFRESHED` → PostgREST клиента переключается на JWT пользователя, RLS применяется к `.table()`.

## Локальная разработка

- `uvicorn app.main:app --reload`
- Реальный Supabase development project.
- **Прокси-переменные и pytest (2026-11-27):** `NO_PROXY` со значением `[::1]` ломает `httpx` — при создании клиента он строит `URLPattern` из записей no-proxy и падает на `InvalidURL: Invalid port: ':1]'`. В таком окружении `tests/auth/test_auth.py::test_register_rejects_reserved_lthub_email` падает только в полном прогоне (предыдущий тест оставляет куку сессии, и следующий запрос доходит до `new_anon_client`). Обход: запуск с `NO_PROXY=` (или без IPv6-литералов в списке). Это окружение, а не дефект кода.
- **Сеть (2026-10-20):** локальная сеть периодически блэкхолит TCP-диапазоны Supabase (`8.47.69.0/24`, `8.6.112.0/24`); DNS исправен (адреса пула ротируются), обрыв — именно на TCP-коннекте, не на резолве. Обход: VPN/прокси (для httpx — `HTTPS_PROXY` в окружении процесса) либо локальный Supabase (`supabase start`, нужен Docker). При недоступности Supabase БД-страницы отдают 503 (таймаут PostgREST 6 с), а не 500. **Рабочий read-only маршрут (2026-11-30):** `curl -H 'Accept-Encoding: identity' https://gal.ravva.su/achievements/{id}` отдаёт обычный HTML; без явного `identity` nginx отдаёт brotli-байты, которые локальный `curl` не декодирует, а прямой `gal-inky.vercel.app` из этой сети таймаутит.

## CI/CD

- GitHub Actions: `.github/workflows/ci.yml` — `ruff check`, `ruff format --check`, `pytest` на push в `main` и PR.
- Push → Vercel (production).
- Локальная проверка: `pytest`, `ruff check .`, `ruff format --check .`, `deslop-please --lang py` (конфигурация — `ruff.toml`, `target-version = "py312"`, одноразовые скрипты исключены).
- Тесты сгруппированы по доменам: `tests/auth/`, `tests/content/`, `tests/platform/`, `tests/rankings/`, `tests/submissions/`; корневые `__init__.py` и `conftest.py` сохранены. Полный прогон 2026-12-04 — **568 passed**; `deslop-please --lang py` — 4 pre-existing замечания (wide-directory `app/services/` и `app/routers/`, shallow `app.services.ranking`, module-cycle `services↔database`).
- Покрытие сохранилось: детерминизм, краевые случаи бутстрэпа и anchored strength, канонические определения SQL-миграций, guard/запись SE и CI, независимость и уникальность голосов топ-5, переход на третьей оценке, вьюха и fallback, видимость доказательств и запрет скрытия верификации создателя, отказоустойчивость входа по нику, OAuth клиент и провайдер, «Мои заявки», сложность/сравнения, живые оценки, роуты, CSRF, resilience, hardening, публичные профили/списки прошедших, заявки топ-5, v1.1–v1.17 сценарии, инварианты 035/036/039, дедупликация и правило приёма заявки D28 (`tests/submissions/test_submission_dedupe.py`, 37 тестов)).
- Bradley–Terry: `scripts/recompute_bt.py` (service role), эксперимент `scripts/bt_experiment.py`; SE/CI — кластерный бутстрэп (`BT_BOOTSTRAP_REPLICATES`, `BT_BOOTSTRAP_SEED`); временный топ-5 — `recompute_temporary_ratings` + `apply_temporary_ratings`; формула/ограничения — `docs/bradley_terry.md`.
- LTHub OAuth: публичный PKCE-клиент `gal`, provider в BankBot `core/oauth.py`; GAL-клиент — `app/routers/lthub_auth.py` + `app/services/lthub_accounts.py`.
- GAL как OAuth-провайдер: `app/services/oauth_provider.py` + `app/routers/oauth.py`; клиент LTHub (`lthub`, публичный, PKCE S256) — статический реестр; LTHub-клиент — `core/gal_oauth.py` (BankBot).
- `ruff` закреплён версией `0.17.4` в `requirements-dev.txt` (CI и локальная проверка совпадают).

## Правила проверки кода

- Всегда прогонять `ruff check` + `ruff format` после изменений.
- Проверять Python-архитектуру через `deslop-please --lang py`; не скрывать диагностики allowlist-исключениями.
- Markdown-файлы линтером не проверяются.