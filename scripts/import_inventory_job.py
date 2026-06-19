from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import database
from core.inventory_loader import load_inventory_from_xls
from core.inventory_text_loader import load_inventory_records_from_text


SUPPORTED_EXTENSIONS = {".xls", ".txt"}


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")


def write_log(log_path: Path, message: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat()
    line = f"[{stamp}] {message}"
    print(line)
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def newest_inventory_file(incoming_dir: Path) -> Path:
    candidates = [
        path
        for path in incoming_dir.iterdir()
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
    ]
    if not candidates:
        raise FileNotFoundError(f"No supported inventory files found in {incoming_dir}")
    return max(candidates, key=lambda path: path.stat().st_mtime)


def backup_sqlite_database(db_path: Path, backup_dir: Path) -> Path:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"loading_planner_pre_import_{utc_stamp()}.db"
    source = sqlite3.connect(str(db_path))
    try:
        dest = sqlite3.connect(str(backup_path))
        try:
            source.backup(dest)
        finally:
            dest.close()
    finally:
        source.close()
    if backup_path.stat().st_size <= 0:
        raise RuntimeError(f"Backup file is empty: {backup_path}")
    return backup_path


def records_from_file(path: Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix == ".xls":
        items = load_inventory_from_xls(str(path))
        return [
            {
                "product_code": "",
                "product_text": item.roll_id,
                "roll_id": item.roll_id,
                "lot": "",
                "order": "",
                "received_date": item.received_date.isoformat(),
                "diameter_cm": item.diameter_cm,
                "width_cm": item.width_cm,
                "qty_rolls": item.qty,
                "weight_kg_per_roll": item.weight_kg,
                "weight_total": item.weight_kg * item.qty,
                "weight_unit": "kg",
            }
            for item in items
        ]
    if suffix == ".txt":
        return load_inventory_records_from_text(path.read_text(encoding="utf-8"))
    raise ValueError(f"Unsupported inventory extension: {path.suffix}")


def loaded_roll_ids() -> set[str]:
    database.init_db()
    seen: set[str] = set()
    with database._connect() as conn:  # reuse app DB path and row factory
        rows = conn.execute("SELECT required_products_json FROM loaded_containers").fetchall()
    for row in rows:
        try:
            products = json.loads(row["required_products_json"] or "[]")
        except json.JSONDecodeError:
            continue
        for product in products:
            roll_id = str(product.get("product") or product.get("roll_id") or "").strip()
            if roll_id:
                seen.add(roll_id)
    return seen


def incoming_roll_ids(records: Iterable[dict]) -> set[str]:
    return {str(record.get("roll_id", "")).strip() for record in records if record.get("roll_id")}


def run_import(
    incoming_dir: Path,
    backup_dir: Path,
    log_path: Path,
    source_file: Path | None = None,
    fail_on_loaded_conflict: bool = False,
) -> int:
    selected = source_file or newest_inventory_file(incoming_dir)
    write_log(log_path, f"Selected inventory file: {selected}")

    backup_path = backup_sqlite_database(database.DB_PATH, backup_dir)
    write_log(log_path, f"Pre-import backup created: {backup_path}")

    records = records_from_file(selected)
    if not records:
        raise ValueError(f"No valid inventory records parsed from {selected}")

    conflicts = sorted(incoming_roll_ids(records) & loaded_roll_ids())
    if conflicts:
        message = f"Incoming inventory contains {len(conflicts)} roll id(s) already loaded: {', '.join(conflicts[:20])}"
        if fail_on_loaded_conflict:
            raise ValueError(message)
        write_log(log_path, f"WARNING {message}")

    inserted = database.replace_inventory_records(records, selected.name)
    summary = database.get_inventory_summary()
    write_log(log_path, f"Import complete: inserted_records={inserted}, total_rolls={summary.get('total_rolls')}")
    write_log(log_path, f"Validation: {json.dumps(summary.get('validation', {}), sort_keys=True)}")
    return inserted


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import the latest inventory file with pre-import backup.")
    parser.add_argument("--incoming-dir", default="incoming_inventory")
    parser.add_argument("--backup-dir", default="backups")
    parser.add_argument("--log-path", default="logs/import_inventory_job.log")
    parser.add_argument("--file", default="", help="Optional explicit inventory file path.")
    parser.add_argument("--fail-on-loaded-conflict", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    incoming_dir = Path(args.incoming_dir)
    backup_dir = Path(args.backup_dir)
    log_path = Path(args.log_path)
    source_file = Path(args.file) if args.file else None
    try:
        run_import(
            incoming_dir=incoming_dir,
            backup_dir=backup_dir,
            log_path=log_path,
            source_file=source_file,
            fail_on_loaded_conflict=args.fail_on_loaded_conflict,
        )
        return 0
    except Exception as exc:
        write_log(log_path, f"ERROR {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
