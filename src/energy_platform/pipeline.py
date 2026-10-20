"""Small full-snapshot pipeline: validate first, then atomically upsert.

Design intent (see docs/DECISIONS.md):
- The source is one CSV covering full reporting history. We re-download and
  reconcile the whole file every run (D1) so upstream corrections/deletions propagate and
  no watermark logic can silently drop late-arriving history.
- Validation happens entirely before any database write: a bad file never
  touches PostgreSQL (D2/D3).
- Every load commits DDL, the ingestion_runs row and all observations in one
  transaction, so replay and failure are both safe (D3).
- Raw snapshots are content-addressed by SHA256 and created exclusively (D10),
  so concurrent or retried runs never truncate a shared file.
"""
import csv
import hashlib
import io
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import psycopg

SOURCE_URL = "https://www.uvek-gis.admin.ch/BFE/ogd/104/ogd104_stromproduktion_swissgrid.csv"
REQUIRED = {"Datum", "Energietraeger", "Produktion_GWh"}

# Hard response cap: the verified snapshot is a few MB; a much larger body
# signals a wrong endpoint or an abusive redirect, not legitimate data.
MAX_BYTES = 20_000_000


@dataclass(frozen=True)
class Observation:
    day: date
    carrier: str
    gwh: Decimal


class SnapshotReductionError(ValueError):
    """Safe, structured diagnostics for a blocked replacement."""

    def __init__(self, details: dict):
        super().__init__("Snapshot reduction exceeds configured limits")
        self.details = details


@dataclass(frozen=True)
class SnapshotPolicy:
    max_removed_fraction: Decimal = Decimal("0.10")
    max_missing_days: int = 7
    allow_reduction: bool = False

    def __post_init__(self):
        if not self.max_removed_fraction.is_finite() or not 0 <= self.max_removed_fraction <= 1:
            raise ValueError("max_removed_fraction must be between 0 and 1")
        if self.max_missing_days < 0:
            raise ValueError("max_missing_days must be nonnegative")


def check_reduction(previous: set, incoming: set, policy: SnapshotPolicy) -> None:
    """Compare absent keys/dates, so new rows cannot conceal deleted history."""
    if not previous or policy.allow_reduction:
        return
    removed = len(previous - incoming)
    missing_days = len({day for day, _ in previous} - {day for day, _ in incoming})
    if (Decimal(removed) > len(previous) * policy.max_removed_fraction
            or missing_days > policy.max_missing_days):
        raise SnapshotReductionError({
            "previous_rows": len(previous), "incoming_rows": len(incoming),
            "removed_rows": removed, "missing_days": missing_days,
            "max_removed_fraction": str(policy.max_removed_fraction),
            "max_missing_days": policy.max_missing_days,
        })


def parse_csv(payload: bytes) -> list[Observation]:
    """Validate the full source and return observations, or raise ValueError.

    Rejects: missing/duplicate columns, empty file, duplicate (day, carrier),
    invalid dates, empty carrier, non-finite or missing values. Extra columns
    are tolerated. Negative values are preserved; their meaning is a source
    question handled downstream, not a parse error.
    """
    reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))
    if len(reader.fieldnames or []) != len(set(reader.fieldnames or [])):
        raise ValueError("Source schema contains duplicate columns")
    if not REQUIRED.issubset(reader.fieldnames or []):
        raise ValueError("Source schema missing required columns")
    result = []
    keys = set()
    for line, row in enumerate(reader, 2):
        try:
            day = date.fromisoformat(row["Datum"])
            carrier = row["Energietraeger"].strip()
            value = Decimal(row["Produktion_GWh"])
            if not carrier or not value.is_finite():
                raise ValueError("Empty carrier or invalid production")
            key = (day, carrier)
            if key in keys:
                raise ValueError("Duplicate date/carrier")
            keys.add(key)
            result.append(Observation(day, carrier, value))
        except (ValueError, InvalidOperation, TypeError, AttributeError) as exc:
            raise ValueError(f"Invalid source record at line {line}: {exc}") from exc
    if not result:
        raise ValueError("Source contains no observations")
    return result


def download(url: str = SOURCE_URL, attempts: int = 3) -> bytes:
    if attempts < 1:
        raise ValueError("attempts must be positive")
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "swiss-energy-data-platform/0.1"})
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = response.read(MAX_BYTES + 1)
            if len(payload) > MAX_BYTES:
                raise ValueError("Source exceeds 20 MB limit")
            return payload
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == attempts - 1:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError("Unreachable")  # loop either returns or raises


DDL = """
CREATE TABLE IF NOT EXISTS ingestion_runs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    loaded_at timestamptz NOT NULL DEFAULT now(),
    source_url text NOT NULL,
    sha256 text NOT NULL CHECK (length(sha256) = 64),
    row_count integer NOT NULL CHECK (row_count > 0)
);
CREATE TABLE IF NOT EXISTS electricity_production (
    production_date date NOT NULL,
    energy_carrier text NOT NULL CHECK (length(energy_carrier) > 0),
    production_gwh numeric NOT NULL CHECK (
        production_gwh NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric)
    ),
    run_id bigint NOT NULL REFERENCES ingestion_runs(id),
    quality_flag text GENERATED ALWAYS AS
        (CASE WHEN production_gwh < 0 THEN 'negative_source_value_review' ELSE 'not_flagged' END) STORED,
    PRIMARY KEY (production_date, energy_carrier)
);
"""


def load(rows: list[Observation], sha256: str, source_url: str,
         *, policy: SnapshotPolicy = SnapshotPolicy()) -> int:
    """Reconcile one authoritative FULL snapshot in ONE transaction.

    Any failure (constraint violation, connection drop) rolls back both the
    ingestion_runs row and every observation, so the database never holds a
    half-applied run. ON CONFLICT makes replay idempotent and lets upstream
    corrections replace prior values without duplicating keys. Keys absent
    from this snapshot are deleted; callers must never pass partial updates.
    """
    if not rows or len({(r.day, r.carrier) for r in rows}) != len(rows):
        raise ValueError("A full snapshot must be nonempty with unique date/carrier keys")
    # libpq reads PGHOST/PGUSER/PGPASSWORD etc. Credentials never enter logs.
    with psycopg.connect(connect_timeout=10) as conn:
        conn.execute(DDL)
        # Serialize snapshot writers before allocating the run ID or changing rows.
        # Ordinary SELECT readers can continue to see the previous committed snapshot.
        conn.execute("LOCK TABLE electricity_production IN SHARE ROW EXCLUSIVE MODE")
        previous = set(conn.execute(
            "SELECT production_date, energy_carrier FROM electricity_production"
        ).fetchall())
        check_reduction(previous, {(r.day, r.carrier) for r in rows}, policy)
        run_id = conn.execute(
            "INSERT INTO ingestion_runs(source_url, sha256, row_count) VALUES (%s,%s,%s) RETURNING id",
            (source_url, sha256, len(rows)),
        ).fetchone()[0]
        with conn.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO electricity_production (production_date, energy_carrier, production_gwh, run_id) VALUES (%s,%s,%s,%s)
                ON CONFLICT (production_date, energy_carrier) DO UPDATE SET
                production_gwh = EXCLUDED.production_gwh, run_id = EXCLUDED.run_id""",
                [(r.day, r.carrier, r.gwh, run_id) for r in rows],
            )
        conn.execute("DELETE FROM electricity_production WHERE run_id <> %s", (run_id,))
    return run_id


def ingest(raw_dir: Path, *, policy: SnapshotPolicy = SnapshotPolicy()) -> dict:
    """Download, snapshot, validate and load. Returns a JSON-serializable summary."""
    payload = download()
    digest = hashlib.sha256(payload).hexdigest()
    raw_dir.mkdir(parents=True, exist_ok=True)
    target = raw_dir / f"{digest}.csv"
    # Content-addressed exclusive creation; concurrent runs cannot truncate it.
    # An existing file whose bytes do not match its name indicates corruption.
    try:
        with target.open("xb") as handle:
            handle.write(payload)
    except FileExistsError:
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError("Existing raw snapshot is corrupted")
    return apply_snapshot(payload, digest, SOURCE_URL, "ingestion_complete", policy)


def replay(raw_dir: Path, digest: str, *, policy: SnapshotPolicy = SnapshotPolicy()) -> dict:
    """Load local bytes only; require the requested SHA256 to match their content."""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Expected a lowercase SHA256 digest")
    with (raw_dir / f"{digest}.csv").open("rb") as handle:
        payload = handle.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise ValueError("Snapshot exceeds 20 MB limit")
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError("Snapshot checksum mismatch")
    return apply_snapshot(payload, digest, f"snapshot:sha256:{digest}", "replay_complete", policy)


def apply_snapshot(payload: bytes, digest: str, source_url: str, event: str,
                   policy: SnapshotPolicy) -> dict:
    rows = parse_csv(payload)
    try:
        run_id = load(rows, digest, source_url, policy=policy)
    except SnapshotReductionError as exc:
        exc.details["sha256"] = digest
        raise
    return {"event": event, "run_id": run_id, "rows": len(rows),
            "sha256": digest, "first_date": str(min(r.day for r in rows)),
            "last_date": str(max(r.day for r in rows)), "source_url": source_url,
            "reduction_override": policy.allow_reduction,
            "negative_values_flagged": sum(r.gwh < 0 for r in rows)}


def verify() -> dict:
    """Reconcile the latest run against stored observations and report coverage.

    This checks internal consistency (row counts, latest run linkage). It does
    not prove upstream completeness or freshness; see Phase 2.
    """
    with psycopg.connect(connect_timeout=10) as conn:
        count, earliest, latest, carriers, flagged = conn.execute(
            "SELECT count(*), min(production_date), max(production_date), count(DISTINCT energy_carrier), count(*) FILTER (WHERE production_gwh < 0) FROM electricity_production"
        ).fetchone()
        run = conn.execute("SELECT id, row_count FROM ingestion_runs ORDER BY id DESC LIMIT 1").fetchone()
        linked = conn.execute("SELECT count(*) FROM electricity_production WHERE run_id = %s", (run[0],)).fetchone()[0] if run else 0
    if not count or not run or linked != run[1] or count != linked:
        raise ValueError("Verification failed: latest run row count does not match stored observations")
    return {"event": "verification_passed", "rows": count, "carriers": carriers,
            "first_date": str(earliest), "last_date": str(latest), "latest_run_rows": linked,
            "negative_values_flagged": flagged, "source_age_days": (date.today() - latest).days}
