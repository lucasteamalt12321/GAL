-- Откат пересчёта BT от 2026-12-01: возвращает точные значения bt_* и bt_updated_at.
-- Применять через Management API (postgres): entire file as one query.
begin;

update public.achievements a
set bt_strength = v.strength,
    bt_rating = v.rating,
    bt_comparisons = v.comparisons,
    bt_rating_se = v.se,
    bt_rating_ci_low = v.ci_low,
    bt_rating_ci_high = v.ci_high,
    bt_updated_at = v.updated_at::timestamptz
from jsonb_to_recordset('[{"id":31,"strength":1.6516963639,"rating":1286.929,"comparisons":12,"se":34.33,"ci_low":1271.9197,"ci_high":1392.5941,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":32,"strength":null,"rating":null,"comparisons":0,"se":null,"ci_low":null,"ci_high":null,"updated_at":null},{"id":33,"strength":-0.2667884721,"rating":953.6541,"comparisons":19,"se":55.7564,"ci_low":874.2961,"ci_high":1075.2097,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":35,"strength":-1.2485312511,"rating":783.1079,"comparisons":20,"se":129.1327,"ci_low":499.9268,"ci_high":1057.1864,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":36,"strength":-0.5857203643,"rating":898.25,"comparisons":21,"se":119.2942,"ci_low":727.1781,"ci_high":1260.4677,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":46,"strength":0.0081826936,"rating":1001.4215,"comparisons":19,"se":47.7459,"ci_low":949.5738,"ci_high":1148.9842,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":47,"strength":-0.2038735147,"rating":964.5835,"comparisons":3,"se":145.8,"ci_low":693.739,"ci_high":1223.6509,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":48,"strength":-0.3156833472,"rating":945.1602,"comparisons":12,"se":41.2579,"ci_low":836.7344,"ci_high":975.3851,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":49,"strength":-0.29575702,"rating":948.6217,"comparisons":12,"se":158.4198,"ci_low":632.1232,"ci_high":1228.1968,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":50,"strength":-0.5439563568,"rating":905.5051,"comparisons":19,"se":111.4825,"ci_low":739.6963,"ci_high":1109.6439,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":51,"strength":-1.4556651897,"rating":747.1251,"comparisons":14,"se":150.9756,"ci_low":440.9052,"ci_high":1044.3415,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":56,"strength":1.0101167566,"rating":1175.4753,"comparisons":24,"se":46.298,"ci_low":1124.1892,"ci_high":1312.5388,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":57,"strength":null,"rating":null,"comparisons":0,"se":null,"ci_low":null,"ci_high":null,"updated_at":null},{"id":59,"strength":null,"rating":null,"comparisons":0,"se":null,"ci_low":null,"ci_high":null,"updated_at":null},{"id":60,"strength":1.4932855029,"rating":1259.4103,"comparisons":17,"se":30.6365,"ci_low":1229.8376,"ci_high":1352.6808,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":67,"strength":null,"rating":null,"comparisons":0,"se":null,"ci_low":null,"ci_high":null,"updated_at":null},{"id":68,"strength":0.8807638869,"rating":1153.0044,"comparisons":12,"se":15.6629,"ci_low":1136.3742,"ci_high":1200.0645,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":69,"strength":-0.1217726192,"rating":978.8459,"comparisons":12,"se":34.5433,"ci_low":898.2937,"ci_high":1010.2039,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":70,"strength":-0.076143576,"rating":986.7725,"comparisons":17,"se":101.1187,"ci_low":806.4283,"ci_high":1151.8343,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":71,"strength":0.5841520148,"rating":1101.4776,"comparisons":5,"se":46.0572,"ci_low":998.7266,"ci_high":1162.6644,"updated_at":"2026-12-01 09:33:16.847087+00"},{"id":72,"strength":-0.5143055075,"rating":910.656,"comparisons":12,"se":49.2937,"ci_low":772.441,"ci_high":939.4343,"updated_at":"2026-12-01 09:33:16.847087+00"}]'::jsonb) as v(
    id bigint,
    strength double precision,
    rating double precision,
    comparisons integer,
    se double precision,
    ci_low double precision,
    ci_high double precision,
    updated_at text
)
where a.id = v.id;

select public.recompute_ranks_internal();

commit;
