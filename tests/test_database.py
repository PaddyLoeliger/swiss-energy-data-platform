import os
from datetime import date
from decimal import Decimal

import psycopg
import pytest

from energy_platform.pipeline import DDL, Observation, SnapshotPolicy, SnapshotReductionError, ingest, load, replay, verify
from unittest.mock import patch

pytestmark = [pytest.mark.integration, pytest.mark.skipif(os.getenv("RUN_INTEGRATION") != "1", reason="Set RUN_INTEGRATION=1 against a dedicated test database")]


@pytest.fixture(autouse=True)
def isolated_database():
    # Refuse to truncate a normal application database.
    with psycopg.connect() as conn:
        assert conn.execute("SELECT current_database()").fetchone()[0].endswith("_test")
        conn.execute(DDL)
        conn.execute("TRUNCATE electricity_production, ingestion_runs RESTART IDENTITY CASCADE")


def test_replay_and_source_correction():
    row = Observation(date(2025, 1, 1), "Wind", Decimal("1.2"))
    load([row], "a" * 64, "fixture")
    load([row], "a" * 64, "fixture")
    load([Observation(row.day, row.carrier, Decimal("1.3"))], "b" * 64, "fixture")
    assert verify()["rows"] == 1
    with psycopg.connect() as conn:
        assert conn.execute("SELECT production_gwh FROM electricity_production").fetchone()[0] == Decimal("1.3")
        assert conn.execute("SELECT count(*) FROM ingestion_runs").fetchone()[0] == 3


def test_transaction_rolls_back_on_bad_row():
    with pytest.raises(psycopg.errors.CheckViolation):
        load([Observation(date(2025, 1, 1), "Wind", Decimal("1")), Observation(date(2025, 1, 2), "Wind", Decimal("NaN"))], "a" * 64, "fixture")
    with psycopg.connect() as conn:
        assert conn.execute("SELECT count(*) FROM electricity_production").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM ingestion_runs").fetchone()[0] == 0


def test_negative_source_values_flagged():
    load([Observation(date(2026, 6, 14), "Speicherkraft", Decimal("-1.5"))], "a" * 64, "fixture")
    assert verify()["negative_values_flagged"] == 1
    with psycopg.connect() as conn:
        assert conn.execute("SELECT quality_flag FROM electricity_production").fetchone()[0] == "negative_source_value_review"


def test_full_snapshot_removes_absent_keys_and_replays():
    rows = [Observation(date(2025, 1, day), "Wind", Decimal(day)) for day in (1, 2, 3)]
    load(rows, "a" * 64, "fixture")
    for _ in range(2):
        run_id = load(rows[:1], "b" * 64, "fixture", policy=SnapshotPolicy(allow_reduction=True))
        assert verify()["rows"] == 1
        with psycopg.connect() as conn:
            assert conn.execute("SELECT production_date, run_id FROM electricity_production").fetchall() == [(rows[0].day, run_id)]
    with psycopg.connect() as conn:
        assert conn.execute("SELECT count(*) FROM ingestion_runs").fetchone()[0] == 3


def test_failed_replacement_preserves_previous_snapshot():
    rows = [Observation(date(2025, 1, day), "Wind", Decimal(day)) for day in (1, 2)]
    run_id = load(rows, "a" * 64, "fixture")
    with pytest.raises(psycopg.errors.CheckViolation):
        load([Observation(rows[0].day, "Wind", Decimal(99)),
              Observation(date(2025, 1, 3), "Wind", Decimal("NaN"))], "b" * 64, "fixture", policy=SnapshotPolicy(allow_reduction=True))
    assert verify()["rows"] == 2
    with psycopg.connect() as conn:
        assert conn.execute("SELECT production_gwh, run_id FROM electricity_production ORDER BY production_date").fetchall() == [(r.gwh, run_id) for r in rows]
        assert conn.execute("SELECT count(*) FROM ingestion_runs").fetchone()[0] == 1


def test_rejected_snapshot_then_offline_recovery(tmp_path):
    import hashlib
    header = "Datum,Energietraeger,Produktion_GWh\n"
    good = (header + "".join(f"2025-01-{day:02d},Wind,{day}\n" for day in range(1, 21))).encode()
    short = (header + "2025-01-20,Wind,999\n").encode()
    with patch("energy_platform.pipeline.download", return_value=good):
        original = ingest(tmp_path)
    with patch("energy_platform.pipeline.download", return_value=short):
        with pytest.raises(SnapshotReductionError) as rejected:
            ingest(tmp_path)
    assert rejected.value.details["removed_rows"] == 19
    assert rejected.value.details["missing_days"] == 19
    assert verify()["rows"] == 20
    with psycopg.connect() as conn:
        assert conn.execute("SELECT count(*) FROM ingestion_runs").fetchone()[0] == 1
        assert conn.execute("SELECT production_gwh FROM electricity_production WHERE production_date = '2025-01-20'").fetchone()[0] == 20
    short_digest = hashlib.sha256(short).hexdigest()
    assert (tmp_path / f"{short_digest}.csv").read_bytes() == short
    with patch("energy_platform.pipeline.download", side_effect=AssertionError("Network forbidden")):
        with pytest.raises(SnapshotReductionError):
            replay(tmp_path, short_digest)
        accepted = replay(tmp_path, short_digest, policy=SnapshotPolicy(allow_reduction=True))
        assert accepted["reduction_override"] is True
        assert verify()["rows"] == 1
        restored = replay(tmp_path, original["sha256"])
        replay(tmp_path, original["sha256"])
    assert verify()["rows"] == 20
    with psycopg.connect() as conn:
        assert conn.execute("SELECT production_gwh FROM electricity_production WHERE production_date = '2025-01-20'").fetchone()[0] == 20
        assert conn.execute("SELECT source_url, sha256 FROM ingestion_runs WHERE id = %s", (restored["run_id"],)).fetchone() == (f"snapshot:sha256:{original['sha256']}", original["sha256"])
        assert conn.execute("SELECT count(*) FROM ingestion_runs").fetchone()[0] == 4
