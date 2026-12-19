# Validation record

This file records dated observations, not a promise of current source freshness or machine state.

## Phase 1

Local validation performed on 12 October 2026 on Windows (reported NT build 26300).

| Check | Observed result |
|---|---|
| Git | 2.52.0.windows.1 |
| VS Code | 1.139.1 |
| Docker server | 20.10.21, Linux containers |
| Compose | v2.13.0 |
| GitHub CLI | 2.101.0, authenticated |
| Host Python | No standalone installation confirmed; Docker supplies Python 3.12 |
| Container build | Passed |
| pytest including real PostgreSQL integration | 15 passed, no skips |
| Live ingestion | 25,098 rows, six carriers |
| Live replay | Same checksum and 25,098 observations; second audit run created |
| SQL verification | 4,183 rows per carrier; latest run count reconciled |
| Local secret | Random .env password; .env confirmed ignored by Git |

Source range: 2015-01-01 through 2026-06-14. Source SHA256:
`7f7afbab454a644eb3462cecfb104bbd657f9abcf38d2ac833bf5b5c8a2e2b73`.

The first live attempt correctly failed the original non-negative check. Inspection found one reported value of -1.5 GWh for Speicherkraft on 2026-06-14. The final implementation preserves this value and flags it for review; it does not assert whether it is a source error or a valid net measure. Validation also reports source age: 120 days on the check date. This alternate endpoint is suitable for demonstrating historical ingestion, not current monitoring without further source investigation.

The test database was stopped after testing. The project database was left available locally at the end of that validation. Existing unrelated containers were not changed.

GitHub Actions passed for implementation commit `fe7d1ea361095ec5f3acec5e815cfb6480486775`: [verified run](https://github.com/PaddyLoeliger/swiss-energy-data-platform/actions/runs/38270109079). The workflow built the image and ran the PostgreSQL-backed test suite on GitHub. Local verification was also rerun successfully after relocating the repository to `C:\Projects\Swiss Energy Platform`.

## Phase 2

Validated on 12 October 2026. Implementation commit: `22d2153353aa7889ce9557d3357ec5fc6f1f30b5`. [Successful GitHub Actions run](https://github.com/PaddyLoeliger/swiss-energy-data-platform/actions/runs/38274342924); its success and commit were rechecked during this documentation audit.

| Check | Observed result |
|---|---|
| dbt/container versions | dbt Core 1.12.5, dbt-postgres 1.11.0, PostgreSQL 16 |
| Ingestion regression suite | 15 passed |
| Analytics integration scenario | 1 passed: three builds plus deliberate unknown-category rejection |
| Real dbt build | Five models and one seed built; 26 data tests: 24 passed, two warnings, zero errors/skips |
| Analytics rows | 4,183 daily rows, 4,183 rolling rows, 25,098 mix rows |
| Quality status | Zero incomplete days, one negative-value day, source age 120 days |
| Historical correction | Daily total 60 -> 67; affected seven-day average 60 -> 61; out-of-window average unchanged |
| Query plans | Broad sequential scan/hash aggregate; selective bitmap index/heap scan |

The 32 dbt build nodes include six model/seed nodes and 26 tests; `PASS=30` in its summary does not mean 30 data tests. The pytest scenario is one test with multiple assertions, not an additional 26 pytest tests. Detailed measurements and caveats are in [PHASE2](PHASE2.md).

## Phases 3-6

Planned only. No implementation, deployment, cost measurement or acceptance test has been performed. Their guides are planning briefs linked from [INDEX](INDEX.md).

## Documentation audit

The 12 October 2026 audit checked documentation against current source/configuration and verified the Phase 2 CI evidence. Only Markdown files changed. It did not repeat live ingestion, claim a newer data snapshot or reclassify known source warnings as passes. Relative links and task references were checked locally; the documentation commit also triggers the existing CI workflow.

## Review fixes — 20 October 2026

Validated locally against the working tree, including existing uncommitted changes. No new commit or remote CI run is claimed.

| Check | Observed result |
|---|---|
| `.\tasks.ps1 test` | 25 passed, no skips |
| `.\tasks.ps1 analytics-test` | 1 passed: three full dbt builds plus deliberate share/category failures |
| Duplicate CSV headers | Rejected, including duplicate optional columns |
| Raw snapshots | Creation, unchanged-file reuse, corruption rejection and invalid-input retention tested without database writes |
| Download cap | Exact limit accepted; oversized response rejected without retry |
| Full-snapshot replacement | Absent keys removed, replay stable, previous snapshot preserved on failed replacement |
| Analytics deletions | Omitted day/carrier in a replacement snapshot becomes missing/incomplete analytics data |
| Share contract | All-NULL and partial shares on positive usable days fail; non-NULL shares on zero-total days fail |
| Documentation | Localhost port 5432, full-snapshot semantics and remaining completeness assumptions recorded |
| `git diff --check` | Passed |

Both Docker test tasks ran sequentially against the isolated `energy_test` database and stopped it afterward. The application database and live source were not refreshed. Historical source measurements and CI evidence above remain dated observations.

Each validated input is now treated as the authoritative full snapshot. A structurally valid but truncated upstream file can therefore remove observations; completeness safeguards, offline replay, backup/restore and coordinated whole-pipeline concurrency remain future work.

## Offline replay and reduction safeguards — 20 October 2026

This follow-up implements the reduction safeguards and offline replay identified above. Local working-tree checks:

| Check | Observed result |
|---|---|
| `.\tasks.ps1 test` | 40 passed, no skips |
| `.\tasks.ps1 analytics-test` | 1 passed, including intentional deletion fixtures using an explicit override |
| Threshold boundaries | Exactly allowed loss passes; losses beyond configured key/date limits fail; added keys cannot hide removed history |
| Rejection safety | A 20-row snapshot followed by a one-row snapshot is rejected without changing measurements or adding a run record; rejected raw bytes remain available |
| Recovery | Explicitly accept the saved reduced snapshot, then restore and replay the original snapshot with network access forbidden in the test; all 20 original values are restored and provenance recorded |
| Replay integrity | Missing file, bad digest, changed bytes, oversized file and invalid CSV all fail before loading |
| CLI | Policy/override forwarding, structured rejection and unexpected-error redaction tested |
| PowerShell task | Parser validation and stubbed Docker argument forwarding passed for default ingestion and customized replay |
| Pipeline image | `docker compose build pipeline` succeeded, making the new CLI available locally |
| `git diff --check` | Passed |

Both database test tasks ran sequentially against isolated `energy_test` and stopped it afterward. No live ingestion or application-database replacement was performed. Final repository inspection found the implementation in commit `e516fd2` (`finalised step 2`). Its GitHub CI run passed on 20 October 2026 (checked 19 December 2026). These documentation updates were committed separately afterwards. Replay restores observations, not a whole database backup; safeguards compare with the current snapshot and cannot detect all gradual loss or incorrect source values.
