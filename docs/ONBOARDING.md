# New here? Start with this page

Audience: an engineer joining the project with no prior context. Time to a working, understood local setup: roughly 30–45 minutes plus Docker image builds.

## What this project is, in one paragraph

It downloads a Swiss federal CSV of daily electricity production, validates it strictly in Python, loads it into PostgreSQL in one transaction, and builds tested dbt models (daily totals, carrier mix, seven-day averages, quality status) on top. It is a portfolio-quality local pipeline: phases 1–2 are implemented and verified; phases 3–6 are planning briefs only. It is deliberately honest about its own limits — a green run does not mean the source data is fresh or clean.

## Your reading order

Read in this sequence. Each step explains the next.

1. **This page** — orientation and your first task.
2. [README](../README.md) — how to start the project locally.
3. [PHASE1](PHASE1.md) — the ingestion pipeline you will run first. Skim the troubleshooting table before you need it.
4. [PHASE2](PHASE2.md) — the dbt models and their data rules. The "Explicit data rules" section is the heart of the analytics.
5. [DECISIONS](DECISIONS.md) — *why* things are built this way. Read this before changing any behavior; each entry cites the enforcing code.
6. [INDEX](INDEX.md), [ROADMAP](ROADMAP.md), [VALIDATION](VALIDATION.md) — status, sequencing and dated evidence. Consult, don't memorize.

## Mental model: where things live

```mermaid
flowchart LR
  csv[SFOE CSV endpoint] --> py[src/energy_platform/pipeline.py]
  py --> raw[(raw volume<br/>SHA256-named snapshots)]
  py --> pg[(PostgreSQL<br/>public schema)]
  pg --> dbt[analytics/models<br/>dbt]
  dbt --> mart[(PostgreSQL<br/>analytics schema)]
```

- [src/energy_platform/pipeline.py](../src/energy_platform/pipeline.py) — download, validate, load, verify. All ingestion logic is here; [cli.py](../src/energy_platform/cli.py) is a thin wrapper.
- [analytics/models/](../analytics/models) — dbt. `staging` cleans, `marts` computes, `monitoring` reports quality. Grain and rules are in [schema.yml](../analytics/models/schema.yml) and as header comments in each SQL file.
- [tasks.ps1](../tasks.ps1) — the main command surface. Standard operations go through `.\tasks.ps1 <task>`.

## Ground rules that will bite you if ignored

- **Never commit `.env`.** `init` generates it; `git check-ignore .env` should print `.env`.
- **Run `test` and `analytics-test` sequentially**, never in parallel — they share one ephemeral test database.
- **Code is baked into images.** After editing Python, run `.\tasks.ps1 build` before `ingest`; your host edits are not live-mounted.
- **Ingestion and replay do not refresh analytics.** After `ingest` or `replay`, run `verify`, `analytics` and `quality` before trusting dashboard numbers. See the Phase 1 replay runbook for recovery and reduction limits.
- **NULLs are intentional.** Incomplete or negative-containing days yield NULL usable totals and rolling averages. Zero-total days remain usable, but their shares are NULL; rolling averages also need seven usable days. These NULLs mean "metric unavailable" — it is the system refusing to fabricate, not a bug.
- **Warnings are deliberate.** dbt freshness and negative-value warnings document source limitations. Do not suppress them to make output look clean.

## Prove it to yourself: a safe first exercise

Do this once, in order, on your own machine. It exercises every layer without touching shared state.

1. `.\tasks.ps1 doctor` then `init`, `build`, `up` — prerequisites and services.
2. `.\tasks.ps1 test` — expect all ingestion tests passed; see [VALIDATION](VALIDATION.md) for dated counts.
3. `.\tasks.ps1 ingest` then `verify` — expect `ingestion_complete` / `verification_passed`. Note `source_age_days` and `negative_values_flagged` in the JSON.
4. Run `ingest` and `verify` **again** — confirm the row count is unchanged and the run ID increased. That is idempotent replay.
5. `.\tasks.ps1 analytics-test` — expect `1 passed`; this runs the full corrections-and-edge-cases scenario against the throwaway database.
6. `.\tasks.ps1 analytics` then `quality` — expect two **warnings** (stale source, one negative-value day), zero errors. Find the negative value: `SELECT * FROM analytics.fct_daily_generation WHERE NOT is_usable_day;`
7. `.\tasks.ps1 explain` — compare the two query plans; understand why one is a sequential scan and the other an index scan (explained in PHASE2).

If every step matched its expectation, you understand the system well enough to change it. If something differs, stop and ask — the docs may have drifted, and that is a finding worth recording, per the maintenance rule in [INDEX](INDEX.md).

## Where to look when stuck

| Question | Answer lives in |
|---|---|
| Command X fails | [PHASE1](PHASE1.md) / [PHASE2](PHASE2.md) troubleshooting tables |
| Why is it built like this? | [DECISIONS](DECISIONS.md) |
| Is phase N actually done? | [VALIDATION](VALIDATION.md) (dated evidence only) |
| What is planned vs real? | [ROADMAP](ROADMAP.md) |

Return to the [documentation index](INDEX.md).
