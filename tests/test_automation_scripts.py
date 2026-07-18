import importlib.util
from pathlib import Path

from core import database


ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _use_temp_db(monkeypatch, tmp_path):
    db_path = tmp_path / "loading_planner.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    return db_path


def test_import_job_creates_backup_and_imports_text_inventory(monkeypatch, tmp_path):
    import_job = _load_script("import_inventory_job.py")
    db_path = _use_temp_db(monkeypatch, tmp_path)
    database.init_db()

    incoming = tmp_path / "incoming"
    backups = tmp_path / "backups"
    log_path = tmp_path / "logs" / "import.log"
    incoming.mkdir()
    source = incoming / "inventory.txt"
    source.write_text(
        "\n".join(
            [
                "Product=SCF-100-40",
                "Diameter=40 in",
                "age=5",
                "Weight=1000 kg",
                "Quantity=2",
            ]
        ),
        encoding="utf-8",
    )

    inserted = import_job.run_import(incoming, backups, log_path, source_file=source)

    assert inserted == 1
    assert db_path.exists()
    assert list(backups.glob("loading_planner_pre_import_*.db"))
    summary = database.get_inventory_summary()
    assert summary["total_rolls"] == 2
    assert "Import complete" in log_path.read_text(encoding="utf-8")


def test_import_job_can_fail_on_loaded_roll_conflict(monkeypatch, tmp_path):
    import_job = _load_script("import_inventory_job.py")
    _use_temp_db(monkeypatch, tmp_path)
    database.init_db()
    database.add_inventory_record(
        {
            "source_file": "test",
            "product_text": "SCF-100-40",
            "roll_id": "SCF-100-40|LOT:TEXT00001|ORD:TEXT00001",
            "lot": "TEXT00001",
            "order_no": "TEXT00001",
            "received_date": "2026-06-01",
            "diameter_cm": 101.6,
            "width_cm": 101.6,
            "qty_rolls": 1,
            "weight_kg_per_roll": 1000,
            "weight_total": 1000,
            "weight_unit": "kg",
        }
    )
    database.consume_inventory_for_completed_loading(
        container_number="TRAILER-1",
        operator_name="Loader",
        operator_pin="session:1",
        started_at="2026-06-19T08:00:00",
        finished_at="2026-06-19T09:00:00",
        required_products=[{"product": "SCF-100-40|LOT:TEXT00001|ORD:TEXT00001", "qty_required": 1}],
    )

    source = tmp_path / "inventory.txt"
    source.write_text(
        "\n".join(
            [
                "Product=SCF-100-40",
                "Diameter=40 in",
                "age=5",
                "Weight=1000 kg",
                "Quantity=2",
            ]
        ),
        encoding="utf-8",
    )

    try:
        import_job.run_import(
            incoming_dir=tmp_path,
            backup_dir=tmp_path / "backups",
            log_path=tmp_path / "logs" / "import.log",
            source_file=source,
            fail_on_loaded_conflict=True,
        )
    except ValueError as exc:
        assert "already loaded" in str(exc)
    else:
        raise AssertionError("Expected loaded-roll conflict to fail")


def test_validation_job_fails_on_empty_inventory(monkeypatch, tmp_path):
    validation_job = _load_script("validate_inventory_job.py")
    _use_temp_db(monkeypatch, tmp_path)
    database.init_db()

    status = validation_job.run_validation(tmp_path / "logs" / "validation.log")

    assert status == 1
