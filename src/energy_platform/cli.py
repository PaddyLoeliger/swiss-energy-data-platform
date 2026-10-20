"""Command-line entry point for ingestion, offline replay and verification.

Unexpected errors are reported as an error *class* only (decision D7): third-party
exceptions can embed connection strings or credentials, so the full message
is deliberately not printed. For line-level validation detail, call
`energy_platform.pipeline.parse_csv` in a private debugging session.
"""
import argparse
import json
import os
import sys
from pathlib import Path
from decimal import Decimal

from energy_platform.pipeline import SnapshotPolicy, SnapshotReductionError, ingest, replay, verify


def main() -> int:
    parser = argparse.ArgumentParser(description="Swiss electricity production pipeline")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("ingest", "replay"):
        sub = commands.add_parser(command)
        if command == "replay":
            sub.add_argument("sha256", help="SHA256 of a saved RAW_DIR/<sha256>.csv")
        sub.add_argument("--max-removed-fraction", default="0.10",
                         help="Maximum fraction of existing observation keys allowed to disappear (default 0.10)")
        sub.add_argument("--max-missing-days", type=int, default=7,
                         help="Maximum existing observed dates allowed to disappear (default 7)")
        sub.add_argument("--allow-reduction", action="store_true",
                         help="Explicitly bypass reduction limits after reviewing this snapshot")
    commands.add_parser("verify")
    args = parser.parse_args()
    try:
        if args.command == "verify":
            result = verify()
        else:
            policy = SnapshotPolicy(Decimal(args.max_removed_fraction), args.max_missing_days, args.allow_reduction)
            raw_dir = Path(os.getenv("RAW_DIR", "data/raw"))
            result = ingest(raw_dir, policy=policy) if args.command == "ingest" else replay(raw_dir, args.sha256, policy=policy)
    except SnapshotReductionError as exc:
        print(json.dumps({"event": "snapshot_rejected", "error_type": type(exc).__name__,
                          **exc.details}), file=sys.stderr)
        return 1
    except Exception as exc:
        # Avoid leaking connection strings or credentials in third-party errors.
        print(json.dumps({"event": "pipeline_failed", "error_type": type(exc).__name__}), file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0
