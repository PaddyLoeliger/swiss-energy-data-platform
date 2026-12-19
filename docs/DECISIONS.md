# Engineering decision log

This file consolidates the deliberate design choices and tradeoffs that are otherwise scattered across the phase guides. Each entry states context, decision, consequence and where the enforcing code or detail lives. Per the maintenance rule in [INDEX](INDEX.md), update this log in the same change that alters a decision.

## D1: Full snapshot, not an incremental feed

- **Context:** SFOE/Swissgrid publishes one CSV covering the full reporting history; upstream corrections and deletions are possible.
- **Decision:** Download and validate the complete file on every run, then upsert by `(production_date, energy_carrier)` and delete absent keys in the same transaction. `load` accepts full snapshots only, never partial updates.
- **Consequence:** Historical corrections propagate automatically and there is no watermark logic to get wrong at ~25k rows. Absent keys are removed. Large losses of keys or observed dates are blocked by D11. Smaller reductions still trust the full-snapshot source contract; these checks cannot prove upstream completeness. Raw snapshots and successful-run metadata are retained.
- **Detail:** [PHASE1](PHASE1.md) "Data and architecture"; [pipeline.py](../src/energy_platform/pipeline.py).

## D2: Retain and flag; never fabricate

- **Context:** The verified snapshot contains one negative measurement (Speicherkraft, 2026-06-14, -1.5 GWh) whose meaning requires source clarification.
- **Decision:** Store signed source values verbatim and flag them via the generated `quality_flag`. Incomplete or negative-containing days have NULL usable totals and suppress affected rolling averages. Shares are also NULL on zero-total days; complete zero-total days remain usable for totals and rolling averages.
- **Consequence:** dbt surfaces two deliberate warnings; a green build is not a freshness or cleanliness claim.
- **Detail:** [PHASE2](PHASE2.md) "Explicit data rules"; [source_quality_warning.sql](../analytics/tests/source_quality_warning.sql).

## D3: One transaction per load

- **Context:** Partial writes would make run metadata disagree with stored observations.
- **Decision:** DDL, the `ingestion_runs` row and all observation upserts and deletion reconciliation commit in a single psycopg transaction; any failure rolls back everything.
- **Consequence:** Replay is safe and failed runs preserve the prior snapshot. A table lock serializes writers before run IDs are allocated. Whole-pipeline overlap remains unsupported: the lock does not order downloads by source vintage or make dbt builds atomic.
- **Detail:** [test_database.py](../tests/test_database.py) `test_transaction_rolls_back_on_bad_row`.

## D4: Full-rebuild dbt models, not incremental models

- **Context:** ~25k source rows; historical corrections rewrite past values.
- **Decision:** Materialize all marts as fully rebuilt tables/views on every `dbt build`.
- **Consequence:** No incremental-watermark defects; build cost is trivial at this scale. Revisit if data volume or build time grows materially.
- **Detail:** [PHASE2](PHASE2.md) "Corrections, performance and limits".

## D5: Warning vs failure test severities

- **Context:** A stale source and known bad source days are facts about the input, not transformation bugs.
- **Decision:** Freshness and unusable-day checks are warning-severity; grain uniqueness, provenance, unknown categories and share/rolling invariants fail the build.
- **Consequence:** Historical analysis can proceed on an imperfect source while structural regressions still block delivery. Warnings must stay visible in demonstrations.
- **Detail:** [source_freshness_warning.sql](../analytics/tests/source_freshness_warning.sql), [source_quality_warning.sql](../analytics/tests/source_quality_warning.sql).

## D6: Exact decimals end to end

- **Context:** Production figures are reported decimals and daily shares must reconcile to one.
- **Decision:** Python `Decimal` through parsing and loading; PostgreSQL `numeric` storage; share reconciliation tolerance of 1e-9.
- **Consequence:** No binary floating-point drift in totals or share tests.
- **Detail:** [pipeline.py](../src/energy_platform/pipeline.py); [mix_reconciles.sql](../analytics/tests/mix_reconciles.sql).

## D7: Safe error reporting

- **Context:** Third-party exceptions can embed connection strings or credentials.
- **Decision:** Unexpected failures print a JSON event with `error_type` only; line-level validation detail is obtained by running `parse_csv` in a private debugging session. The controlled `SnapshotReductionError` reports only counts, policy limits and the snapshot checksum so operators can inspect and replay the exact rejected input.
- **Consequence:** Credential hygiene at the cost of harder first-pass debugging; the tradeoff is intentional.
- **Detail:** [cli.py](../src/energy_platform/cli.py); [PHASE1](PHASE1.md) troubleshooting.

## D8: One shared ephemeral test database

- **Context:** Both the ingestion integration tests and the dbt scenario test truncate the raw tables.
- **Decision:** A single tmpfs-backed `energy_test` database; fixtures refuse databases whose names do not end in `_test`; `test` and `analytics-test` must run sequentially and never against application data.
- **Consequence:** Strong isolation from real data, but no parallel test execution.
- **Detail:** [compose.yaml](../compose.yaml); test fixtures; [PHASE2](PHASE2.md).

## D9: Docker-first execution

- **Context:** Reproducibility across machines; reviewers may lack a host Python installation.
- **Decision:** All tasks run through `tasks.ps1` and Compose; host Python is optional. Direct dependencies are pinned; image digests and transitive dependencies are not fully locked.
- **Consequence:** Reproducible workflows, not byte-for-byte reproducible environments.
- **Detail:** [README](../README.md); [Dockerfile](../Dockerfile); [Dockerfile.analytics](../Dockerfile.analytics).

## D10: Content-addressed raw snapshots

- **Context:** Replay integrity requires knowing the exact input bytes.
- **Decision:** Raw snapshots are named by SHA256 and created exclusively (`xb`); a checksum mismatch on an existing file stops ingestion.
- **Consequence:** Corrupt partial writes are detected rather than silently reused. Snapshots accumulate until pruned manually; no retention job exists yet.
- **Detail:** [pipeline.py](../src/energy_platform/pipeline.py); [PHASE1](PHASE1.md) recovery.

## D11: Guard reductions and replay exact saved bytes

- **Context:** Authoritative replacement can erase valid history if the upstream full snapshot is truncated.
- **Decision:** Under the snapshot writer lock, compare existing keys/dates to incoming keys/dates. Reject more than 10% missing keys or more than seven entirely missing observed dates by default. Both limits are configurable; an explicit per-invocation override permits reviewed reductions.
- **Consequence:** New rows cannot conceal deleted history. Exact-boundary losses pass. There is no baseline for the first load, and gradual loss or bad values still need independent source checks.
- **Recovery:** Replay a retained CSV by SHA256 with the same validation and guard. Replay uses no source HTTP request and records local replay provenance. It does not rebuild dbt automatically or provide an independent backup. Override use appears in the CLI success event; durable failure/override auditing is still future work.
- **Detail:** [PHASE1](PHASE1.md) "Offline replay and reduction safeguards"; `SnapshotPolicy`, `check_reduction` and `replay` in [pipeline.py](../src/energy_platform/pipeline.py).

Return to the [documentation index](INDEX.md).
