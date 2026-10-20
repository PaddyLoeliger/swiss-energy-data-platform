from datetime import date
from decimal import Decimal
from unittest.mock import patch
from unittest.mock import MagicMock
import hashlib
import urllib.error

import pytest

from energy_platform.pipeline import (
    SOURCE_URL, SnapshotPolicy, SnapshotReductionError, check_reduction,
    download, ingest, load, parse_csv, replay,
)

HEADER = "Datum,Energietraeger,Produktion_GWh\n"


def test_bom_decimal_and_extra_column():
    row = parse_csv(b"\xef\xbb\xbfDatum,Energietraeger,Produktion_GWh,extra\n2025-01-01,Wind,0.1,ignored\n")[0]
    assert (row.day, row.carrier, row.gwh) == (date(2025, 1, 1), "Wind", Decimal("0.1"))


def test_negative_source_value_preserved():
    assert parse_csv((HEADER + "2026-06-14,Speicherkraft,-1.5\n").encode())[0].gwh == Decimal("-1.5")


@pytest.mark.parametrize("body", ["", "2025-02-30,Wind,1\n", "2025-01-01,,1\n", "2025-01-01,Wind,NaN\n", "2025-01-01,Wind,Infinity\n", "2025-01-01,Wind,\n", "2025-01-01,Wind,1\n2025-01-01,Wind,2\n"])
def test_invalid_records_rejected(body):
    with pytest.raises(ValueError):
        parse_csv((HEADER + body).encode())


def test_schema_drift():
    with pytest.raises(ValueError, match="schema"):
        parse_csv(b"date,value\n2025-01-01,1\n")


def test_retry_exhaustion():
    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")) as request, patch("time.sleep"):
        with pytest.raises(urllib.error.URLError):
            download()
        assert request.call_count == 3


def test_retry_recovers():
    from unittest.mock import MagicMock
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b"data"
    with patch("urllib.request.urlopen", side_effect=[TimeoutError(), response]), patch("time.sleep"):
        assert download() == b"data"


@pytest.mark.parametrize("columns", [
    "Datum,Energietraeger,Produktion_GWh,Produktion_GWh",
    "Datum,Energietraeger,Produktion_GWh,extra,extra",
])
def test_duplicate_headers_rejected(columns):
    with pytest.raises(ValueError, match="duplicate columns"):
        parse_csv((columns + "\n2025-01-01,Wind,10,999,ignored\n").encode())


@pytest.mark.parametrize("size", [8, 9])
def test_download_size_limit(size):
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b"x" * size
    with patch("energy_platform.pipeline.MAX_BYTES", 8), patch("urllib.request.urlopen", return_value=response) as request:
        if size == 8:
            assert download() == b"x" * size
        else:
            with pytest.raises(ValueError, match="limit"):
                download()
        response.__enter__.return_value.read.assert_called_once_with(9)
        assert request.call_count == 1


def test_snapshot_saved_and_reused(tmp_path):
    payload = (HEADER + "2025-01-01,Wind,1.2\n").encode()
    digest = hashlib.sha256(payload).hexdigest()
    raw_dir = tmp_path / "raw"
    with patch("energy_platform.pipeline.download", return_value=payload), patch("energy_platform.pipeline.load", return_value=7) as loader:
        first = ingest(raw_dir)
        target = raw_dir / f"{digest}.csv"
        assert target.read_bytes() == payload
        modified = target.stat().st_mtime_ns
        assert ingest(raw_dir) == first
        assert target.stat().st_mtime_ns == modified
        assert list(raw_dir.iterdir()) == [target]
        assert first["sha256"] == digest and first["run_id"] == 7
        loader.assert_called_with(parse_csv(payload), digest, SOURCE_URL, policy=SnapshotPolicy())
        assert loader.call_count == 2


def test_corrupt_snapshot_blocks_load(tmp_path):
    payload = (HEADER + "2025-01-01,Wind,1\n").encode()
    target = tmp_path / f"{hashlib.sha256(payload).hexdigest()}.csv"
    target.write_bytes(b"partial write")
    with patch("energy_platform.pipeline.download", return_value=payload), patch("energy_platform.pipeline.load") as loader:
        with pytest.raises(ValueError, match="corrupted"):
            ingest(tmp_path)
        loader.assert_not_called()
    assert target.read_bytes() == b"partial write"


def test_invalid_snapshot_retained_without_database_write(tmp_path):
    payload = (HEADER + "2025-01-01,Wind,NaN\n").encode()
    with patch("energy_platform.pipeline.download", return_value=payload), patch("energy_platform.pipeline.load") as loader:
        with pytest.raises(ValueError, match="Invalid source record"):
            ingest(tmp_path)
        loader.assert_not_called()
    assert (tmp_path / f"{hashlib.sha256(payload).hexdigest()}.csv").read_bytes() == payload


def test_empty_or_duplicate_snapshot_rejected_before_connect():
    row = parse_csv((HEADER + "2025-01-01,Wind,1\n").encode())[0]
    with patch("energy_platform.pipeline.psycopg.connect") as connect:
        for rows in ([], [row, row]):
            with pytest.raises(ValueError, match="nonempty with unique"):
                load(rows, "a" * 64, "fixture")
        connect.assert_not_called()


@pytest.mark.parametrize("fraction,days", [("NaN", 7), ("Infinity", 7), ("-0.1", 7), ("1.1", 7), ("0.1", -1)])
def test_invalid_reduction_policy(fraction, days):
    with pytest.raises(ValueError):
        SnapshotPolicy(Decimal(fraction), days)


def test_reduction_thresholds_and_new_keys_do_not_hide_loss():
    previous = {(date(2025, 1, day), carrier) for day in range(1, 11) for carrier in ("Wind", "Solar")}
    boundary = previous - {(date(2025, 1, 1), c) for c in ("Wind", "Solar")}
    check_reduction(previous, boundary, SnapshotPolicy())  # exactly 10% allowed
    reduced = boundary - {(date(2025, 1, 2), "Wind")}
    with pytest.raises(SnapshotReductionError) as failure:
        check_reduction(previous, reduced | {(date(2025, 2, d), "Wind") for d in range(1, 21)}, SnapshotPolicy())
    assert failure.value.details["removed_rows"] == 3
    assert failure.value.details["missing_days"] == 1
    check_reduction(previous, reduced, SnapshotPolicy(Decimal("0.15"), 1))
    check_reduction(previous, reduced, SnapshotPolicy(allow_reduction=True))


def test_missing_date_limit_independent_of_fraction():
    previous = {(date(2025, 1, day), "Wind") for day in range(1, 21)}
    check_reduction(previous, {key for key in previous if key[0].day > 7}, SnapshotPolicy(Decimal(1), 7))
    with pytest.raises(SnapshotReductionError):
        check_reduction(previous, {key for key in previous if key[0].day > 8}, SnapshotPolicy(Decimal(1), 7))
    check_reduction(set(), previous, SnapshotPolicy(Decimal(0), 0))


def test_offline_replay_checks_hash_and_records_local_provenance(tmp_path):
    payload = (HEADER + "2025-01-01,Wind,1.2\n").encode()
    digest = hashlib.sha256(payload).hexdigest()
    (tmp_path / f"{digest}.csv").write_bytes(payload)
    with patch("energy_platform.pipeline.download", side_effect=AssertionError("Network forbidden")), patch("energy_platform.pipeline.load", return_value=8) as loader:
        result = replay(tmp_path, digest)
        assert result["event"] == "replay_complete"
        assert result["reduction_override"] is False
        loader.assert_called_once_with(parse_csv(payload), digest, f"snapshot:sha256:{digest}", policy=SnapshotPolicy())


@pytest.mark.parametrize("case", ["missing", "corrupt", "oversized", "invalid_csv", "invalid_digest"])
def test_bad_replay_never_loads(tmp_path, case):
    payload = b"bad schema\n" if case == "invalid_csv" else (HEADER + "2025-01-01,Wind,1\n").encode()
    digest = hashlib.sha256(payload).hexdigest()
    target = tmp_path / f"{digest}.csv"
    if case != "missing":
        target.write_bytes(b"corrupt" if case == "corrupt" else payload)
    with patch("energy_platform.pipeline.MAX_BYTES", 1 if case == "oversized" else 20_000_000), patch("energy_platform.pipeline.load") as loader, patch("energy_platform.pipeline.download") as network:
        with pytest.raises((ValueError, FileNotFoundError)):
            replay(tmp_path, "../bad" if case == "invalid_digest" else digest)
        loader.assert_not_called()
        network.assert_not_called()


def test_cli_replay_options_and_safe_rejection(monkeypatch, capsys):
    from energy_platform.cli import main
    monkeypatch.setenv("RAW_DIR", "/saved")
    monkeypatch.setattr("sys.argv", ["energy", "replay", "a" * 64, "--max-removed-fraction", "0.25", "--max-missing-days", "3", "--allow-reduction"])
    with patch("energy_platform.cli.replay", return_value={"event": "replay_complete"}) as replay_call:
        assert main() == 0
        assert replay_call.call_args.kwargs["policy"] == SnapshotPolicy(Decimal("0.25"), 3, True)
    monkeypatch.setattr("sys.argv", ["energy", "ingest"])
    with patch("energy_platform.cli.ingest", side_effect=SnapshotReductionError({"removed_rows": 12})):
        assert main() == 1
    assert '"event": "snapshot_rejected"' in capsys.readouterr().err
    with patch("energy_platform.cli.ingest", side_effect=RuntimeError("secret-password")):
        assert main() == 1
    assert "secret-password" not in capsys.readouterr().err
