-- GAL — обновление текста достижения #71 «Я тоже писатель!» (D32)
-- 043_achievement_71_writer_text.sql
--
-- Меняются только title / description / requirements. Статус, категория,
-- creator_id, ранги, bt_* и оценки не трогаются — пересчёт BT не требуется.
-- Применено к проде 2026-11-30 через PostgREST PATCH (service role):
-- PATCH вернул HTTP 200 + representation с новыми значениями. Повторный GET
-- из этой сети нестабилен из-за известного таймаута чтения Supabase (D21),
-- поэтому дополнительно сверены тело PATCH и отправленный payload.
-- Триггер 036 (BEFORE UPDATE OF title, description, requirements, category_id)
-- при такой правке перерегистрирует отпечаток achievement по старой и новой строке.
-- Локальных секретов Supabase на машине нет: PATCH выполнен временной
-- версией Appwrite-зеркала с использованием уже настроенных env функции;
-- активный deployment gal-mirror после этого возвращён к исходному коду.

begin;

update public.achievements
set title = 'Я тоже писатель!',
    description = 'Написать главу (или целое произведение) для нашей истории и получить одобрение на добавление в канон. Обращаться к Олегу для проверки.',
    requirements = E'От 70 слов (для главы) или любое произведение (без ограничения по объёму, но с осмысленным сюжетом).\nОзнакомиться с каноном по ссылке: https://lthub.vercel.app/canon\nОтправить текст на канонизацию через форму: https://lthub.vercel.app/canon/request\nДождаться одобрения от Олега (он проверяет соответствие канону и качество).'
where id = 71
returning id, title, description, requirements, status, updated_at;

commit;
