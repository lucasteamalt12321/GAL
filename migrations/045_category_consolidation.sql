-- GAL — консолидация категорий достижений (D42)
-- 045_category_consolidation.sql
--
-- 12 категорий (из них 5 пустых) сводятся к 5 осмысленным:
-- games, creativity-tech, learning, lifestyle, community.
-- Меняются только categories и achievements.category_id. Статусы, ранги,
-- bt_* и оценки не трогаются — пересчёт BT не требуется. Триггер 036
-- перерегистрирует отпечаток достижения при смене category_id, это ожидаемо.
-- Старые slug'и обрабатываются редиректами в app/services/achievements.py.

begin;

insert into public.categories (name, slug)
values
    ('Игры', 'games'),
    ('Творчество и технологии', 'creativity-tech'),
    ('Обучение и интеллект', 'learning'),
    ('Здоровье и быт', 'lifestyle'),
    ('Сообщество и юмор', 'community')
on conflict (slug) do update set name = excluded.name;

with mapping(old_slug, new_slug) as (
    values
        ('geometry-dash', 'games'),
        ('minecraft', 'games'),
        ('music', 'creativity-tech'),
        ('piano', 'creativity-tech'),
        ('programming', 'creativity-tech'),
        ('creativity', 'creativity-tech'),
        ('chess', 'learning'),
        ('education', 'learning'),
        ('science', 'learning'),
        ('sport-health', 'lifestyle'),
        ('household', 'lifestyle'),
        ('other', 'community')
)
update public.achievements as a
set category_id = target.id
from public.categories as old
join mapping as m on m.old_slug = old.slug
join public.categories as target on target.slug = m.new_slug
where a.category_id = old.id;

-- «Лорд стикмэнов» — игровое достижение, а не комьюнити: переносим из
-- «Другое» отдельно, потому что остальные достижения «Другого» — социальные.
update public.achievements
set category_id = (select id from public.categories where slug = 'games')
where id = 73
  and category_id = (select id from public.categories where slug = 'community');

-- Удаляем все старые и пустые категории. Если по какой-то причине на
-- категорию ещё ссылается достижение, она остаётся — данные не теряем.
delete from public.categories as c
where c.slug not in ('games', 'creativity-tech', 'learning', 'lifestyle', 'community')
  and not exists (
      select 1 from public.achievements as a where a.category_id = c.id
  );

commit;
