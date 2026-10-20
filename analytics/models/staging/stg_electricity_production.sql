-- Staging: one row per observed (date, carrier) from the raw ingestion table.
-- Preserves signed source values, the negative-value flag and run lineage;
-- adds is_non_negative for downstream completeness/usability rules.
select
    production_date,
    energy_carrier,
    production_gwh,
    run_id,
    quality_flag,
    production_gwh >= 0 as is_non_negative
from {{ source('energy_raw', 'electricity_production') }}
