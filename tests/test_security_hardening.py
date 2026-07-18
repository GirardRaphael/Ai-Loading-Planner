import sqlite3

from core import database


def _use_temp_db(monkeypatch, tmp_path):
    db_path = tmp_path / "loading_planner.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    return db_path


def test_bootstrap_admin_uses_env_password(monkeypatch, tmp_path):
    _use_temp_db(monkeypatch, tmp_path)
    monkeypatch.setenv("LP_BOOTSTRAP_ADMIN_PASSWORD", "StrongPass123!")

    database.init_db()
    user = database.get_user_by_username("admin")

    assert user is not None
    assert database.verify_password("StrongPass123!", user["password_hash"])
    assert not database.verify_password("admin123", user["password_hash"])


def test_session_is_persisted_as_hash(monkeypatch, tmp_path):
    db_path = _use_temp_db(monkeypatch, tmp_path)
    database.init_db()

    token = database.create_session(
        {"id": 1, "username": "admin", "full_name": "Admin", "role": "admin"},
        hours=1,
    )

    assert database.get_session(token)["username"] == "admin"
    with sqlite3.connect(db_path) as conn:
        stored = conn.execute("SELECT token_hash FROM auth_sessions").fetchone()[0]
    assert stored != token


def test_operator_pin_is_hashed_and_not_listed(monkeypatch, tmp_path):
    db_path = _use_temp_db(monkeypatch, tmp_path)
    database.init_db()

    operator = database.add_or_update_operator("Loader One", "1234", 1)
    found = database.get_operator_by_pin("1234")
    listed = database.list_operators()

    assert operator["operator_name"] == "Loader One"
    assert found["operator_name"] == "Loader One"
    assert "pin" not in listed[0]
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT pin, pin_hash FROM operators").fetchone()
    assert row[0] != "1234"
    assert row[1].startswith("pbkdf2_sha256$")


def test_ready_plan_save_creates_reservations_atomically(monkeypatch, tmp_path):
    db_path = _use_temp_db(monkeypatch, tmp_path)
    database.init_db()

    saved = database.save_ready_to_ship_plans(
        "40FT_CONTAINER",
        [
            {
                "container_number": "QC-1",
                "loading_sheet": "sheet",
                "required_products": [{"product": "ROLL-1", "qty_required": 2}],
                "placed_rolls": [],
                "equipment_dimensions": {},
            }
        ],
    )

    assert saved[0]["ready_plan_id"] > 0
    with sqlite3.connect(db_path) as conn:
        reservation = conn.execute(
            "SELECT ready_plan_id, roll_id, qty_reserved FROM plan_reservations"
        ).fetchone()
    assert reservation == (saved[0]["ready_plan_id"], "ROLL-1", 2)


def test_completed_loading_consumes_used_rolls_from_inventory(monkeypatch, tmp_path):
    db_path = _use_temp_db(monkeypatch, tmp_path)
    database.init_db()
    database.add_inventory_record(
        {
            "source_file": "test",
            "product_text": "ROLL-1",
            "roll_id": "ROLL-1",
            "lot": "L1",
            "order_no": "O1",
            "received_date": "2026-01-01",
            "diameter_cm": 100,
            "width_cm": 100,
            "qty_rolls": 3,
            "weight_kg_per_roll": 1000,
            "weight_total": 3000,
            "weight_unit": "kg",
        }
    )

    result = database.consume_inventory_for_completed_loading(
        container_number="TRAILER-1",
        operator_name="Loader One",
        operator_pin="session:1",
        started_at="2026-06-18T10:00:00",
        finished_at="2026-06-18T11:00:00",
        required_products=[{"product": "ROLL-1", "qty_required": 2}],
    )

    assert result["consumed"] == [{"product": "ROLL-1", "qty_consumed": 2}]
    with sqlite3.connect(db_path) as conn:
        remaining = conn.execute(
            "SELECT qty_rolls FROM inventory_records WHERE roll_id = 'ROLL-1'"
        ).fetchone()[0]
    assert remaining == 1
