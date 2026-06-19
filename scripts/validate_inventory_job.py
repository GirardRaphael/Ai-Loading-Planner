from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import database


def write_log(log_path: Path, message: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat()
    line = f"[{stamp}] {message}"
    print(line)
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def run_validation(log_path: Path, strict: bool = False) -> int:
    database.init_db()
    summary = database.get_inventory_summary()
    validation = summary.get("validation", {})

    write_log(log_path, f"Inventory summary: {json.dumps(summary, sort_keys=True)}")

    if int(summary.get("records_count", 0)) <= 0 or int(summary.get("total_rolls", 0)) <= 0:
        write_log(log_path, "ERROR inventory is empty")
        return 1

    suspicious_weight = int(validation.get("suspicious_weight_records", 0))
    suspicious_dimensions = int(validation.get("suspicious_dimension_records", 0))
    duplicate_groups = int(validation.get("duplicate_inventory_groups", 0))

    if duplicate_groups:
        write_log(log_path, f"ERROR duplicate inventory groups detected: {duplicate_groups}")
        return 1

    if suspicious_weight or suspicious_dimensions:
        message = (
            "WARNING suspicious inventory values: "
            f"weight_records={suspicious_weight}, dimension_records={suspicious_dimensions}"
        )
        write_log(log_path, message)
        return 1 if strict else 0

    write_log(log_path, "Inventory validation completed successfully")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate inventory database health for automation.")
    parser.add_argument("--log-path", default="logs/validate_inventory_job.log")
    parser.add_argument("--strict", action="store_true", help="Fail on suspicious dimensions or weights.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        return run_validation(Path(args.log_path), strict=args.strict)
    except Exception as exc:
        write_log(Path(args.log_path), f"ERROR {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
