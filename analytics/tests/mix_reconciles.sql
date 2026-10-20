select f.production_date
from {{ ref('fct_daily_generation') }} f
left join {{ ref('fct_daily_generation_mix') }} m using (production_date)
group by f.production_date, f.is_usable_day, f.usable_total_gwh
having count(m.energy_carrier) <> (select count(*) from {{ ref('dim_energy_carrier') }})
    or count(generation_share) <> case
        when f.is_usable_day and f.usable_total_gwh > 0
        then (select count(*) from {{ ref('dim_energy_carrier') }})
        else 0 end
    or (count(generation_share) > 0 and abs(sum(generation_share) - 1) > 0.000000001)
    or bool_or(generation_share < 0 or generation_share > 1)
    or bool_or(not f.is_usable_day and generation_share is not null)
