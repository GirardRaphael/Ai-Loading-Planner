from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.models import RollItem

DB_PATH = Path(os.getenv("LP_DB_PATH", Path(__file__).resolve().parent.parent / "data" / "loading_planner.db"))
PBKDF2_ITERATIONS = 260_000
SESSION_HOURS = int(os.getenv("LP_SESSION_HOURS", "12"))


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), PBKDF2_ITERATIONS).hex()
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        if stored_hash.startswith("pbkdf2_sha256$"):
            _, iterations, salt, digest = stored_hash.split("$", 3)
            calculated = hashlib.pbkdf2_hmac(
                "sha256", password.encode(), salt.encode(), int(iterations)
            ).hex()
            return hmac.compare_digest(calculated, digest)
        salt, hashed = stored_hash.split(":", 1)
        legacy = hashlib.sha256((salt + password).encode()).hexdigest()
        return hmac.compare_digest(legacy, hashed)
    except Exception:
        return False


def password_needs_rehash(stored_hash: str) -> bool:
    if not stored_hash.startswith("pbkdf2_sha256$"):
        return True
    try:
        _, iterations, _, _ = stored_hash.split("$", 3)
        return int(iterations) < PBKDF2_ITERATIONS
    except Exception:
        return True


def hash_pin(pin: str) -> str:
    return hash_password(pin)


def verify_pin(pin: str, stored_hash: str) -> bool:
    return verify_password(pin, stored_hash)


def _hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def init_db() -> None:
    with _connect() as conn:
        # --- inventory_records ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_file TEXT,
                product_code TEXT,
                product_text TEXT,
                roll_id TEXT NOT NULL,
                lot TEXT,
                order_no TEXT,
                received_date TEXT NOT NULL,
                diameter_cm REAL NOT NULL,
                width_cm REAL NOT NULL,
                qty_rolls INTEGER NOT NULL,
                weight_kg_per_roll REAL NOT NULL,
                weight_total REAL,
                weight_unit TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_inventory_roll_id ON inventory_records(roll_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_inventory_received ON inventory_records(received_date)")
        _merge_duplicate_inventory_records(conn)
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS ux_inventory_natural_key
            ON inventory_records (
                roll_id, lot, order_no, received_date,
                diameter_cm, width_cm, weight_kg_per_roll, weight_unit
            )
            """
        )

        # --- users ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                full_name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'operator',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_users_username ON users(username)")
        default_admin = conn.execute(
            "SELECT id, password_hash FROM users WHERE username='admin'"
        ).fetchone()
        if default_admin and verify_password("admin123", default_admin["password_hash"]):
            if os.getenv("LP_ALLOW_INSECURE_DEFAULT_ADMIN", "").lower() not in {"1", "true", "yes"}:
                conn.execute("UPDATE users SET active = 0 WHERE id = ?", (default_admin["id"],))

        user_count = conn.execute("SELECT COUNT(*) AS c FROM users WHERE active = 1").fetchone()["c"]
        bootstrap_password = os.getenv("LP_BOOTSTRAP_ADMIN_PASSWORD", "").strip()
        bootstrap_username = os.getenv("LP_BOOTSTRAP_ADMIN_USERNAME", "admin").strip() or "admin"
        if not user_count and bootstrap_password:
            existing_bootstrap = conn.execute(
                "SELECT id FROM users WHERE username = ?", (bootstrap_username,)
            ).fetchone()
            if existing_bootstrap:
                conn.execute(
                    "UPDATE users SET password_hash = ?, full_name = ?, role = ?, active = 1 WHERE id = ?",
                    (hash_password(bootstrap_password), "Administrator", "admin", existing_bootstrap["id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO users (username, password_hash, full_name, role, active) VALUES (?, ?, ?, ?, ?)",
                    (bootstrap_username, hash_password(bootstrap_password), "Administrator", "admin", 1),
                )

        # --- operators ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS operators (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operator_name TEXT NOT NULL,
                pin TEXT NOT NULL UNIQUE,
                pin_hash TEXT,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_operators_pin ON operators(pin)")
        try:
            conn.execute("ALTER TABLE operators ADD COLUMN pin_hash TEXT DEFAULT ''")
        except Exception:
            pass
        conn.execute("CREATE INDEX IF NOT EXISTS idx_operators_pin_hash ON operators(pin_hash)")
        conn.execute(
            """
            UPDATE operators
            SET pin_hash = 'legacy:' || pin
            WHERE pin_hash IS NULL OR pin_hash = ''
            """
        )

        # --- equipment_profiles ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS equipment_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                internal_length_ft REAL NOT NULL,
                internal_width_ft REAL NOT NULL,
                internal_height_ft REAL NOT NULL,
                max_payload_kg INTEGER NOT NULL,
                door_width_ft REAL,
                door_height_ft REAL,
                active INTEGER NOT NULL DEFAULT 1,
                is_builtin INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        # Seed built-in equipment
        for name, lft, wft, hft, kg in [
            ("40FT_CONTAINER", 40, 8, 8, 26000),
            ("53FT_TRAILER", 53, 8, 8, 19277),
            ("50FT_WAGON", 50, 10, 10, 95255),
        ]:
            conn.execute(
                """
                INSERT OR IGNORE INTO equipment_profiles
                    (name, internal_length_ft, internal_width_ft, internal_height_ft, max_payload_kg, is_builtin)
                VALUES (?, ?, ?, ?, ?, 1)
                """,
                (name, lft, wft, hft, kg),
            )

        # --- loading_completions ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS loading_completions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                container_number TEXT NOT NULL,
                operator_name TEXT NOT NULL,
                operator_pin TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                required_products_json TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        # --- ready_to_ship_containers ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ready_to_ship_containers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                equipment TEXT NOT NULL,
                planned_container_number TEXT,
                loading_sheet TEXT NOT NULL,
                required_products_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'ready',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ready_status ON ready_to_ship_containers(status)")

        # --- loaded_containers ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS loaded_containers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ready_plan_id INTEGER,
                equipment TEXT,
                container_number TEXT NOT NULL,
                operator_name TEXT NOT NULL,
                operator_pin TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                loading_sheet TEXT NOT NULL,
                required_products_json TEXT NOT NULL,
                placed_rolls_json TEXT DEFAULT '[]',
                equipment_dimensions_json TEXT DEFAULT '{}',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_loaded_container_number ON loaded_containers(container_number)")

        # --- plan_reservations ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS plan_reservations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ready_plan_id INTEGER NOT NULL,
                roll_id TEXT NOT NULL,
                qty_reserved INTEGER NOT NULL DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_res_plan ON plan_reservations(ready_plan_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_res_roll ON plan_reservations(roll_id)")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER,
                username TEXT NOT NULL,
                full_name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_auth_sessions_expires ON auth_sessions(expires_at)")

        # Migrate existing tables — add columns if they don't exist yet
        for tbl, col, default in [
            ("loaded_containers",        "placed_rolls_json",        "'[]'"),
            ("loaded_containers",        "equipment_dimensions_json", "'{}'"),
            ("ready_to_ship_containers", "placed_rolls_json",        "'[]'"),
            ("ready_to_ship_containers", "equipment_dimensions_json", "'{}'"),
            ("ready_to_ship_containers", "admin_notes",              "''"),
            ("operators",                "pin_hash",                 "''"),
        ]:
            try:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} TEXT DEFAULT {default}")
            except Exception:
                pass  # column already exists


# =============================================================================
# AUTH / USERS
# =============================================================================

def get_user_by_username(username: str) -> Optional[Dict]:
    init_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, full_name, role, active FROM users WHERE username = ? AND active = 1",
            (username.strip(),),
        ).fetchone()
    return dict(row) if row else None


def update_user_password_hash(user_id: int, password_hash: str) -> None:
    init_db()
    with _connect() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, int(user_id)))


def create_session(user: Dict, hours: int = SESSION_HOURS) -> str:
    init_db()
    token = secrets.token_urlsafe(48)
    expires = datetime.now(timezone.utc) + timedelta(hours=max(1, int(hours)))
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO auth_sessions (token_hash, user_id, username, full_name, role, expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                _hash_session_token(token),
                user.get("id"),
                str(user.get("username", "")),
                str(user.get("full_name", "")),
                str(user.get("role", "")),
                expires.isoformat(),
            ),
        )
        conn.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (datetime.now(timezone.utc).isoformat(),))
    return token


def get_session(token: str) -> Optional[Dict]:
    init_db()
    if not token:
        return None
    token_hash = _hash_session_token(token)
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT user_id, username, full_name, role, expires_at
            FROM auth_sessions
            WHERE token_hash = ? AND expires_at > ?
            """,
            (token_hash, now),
        ).fetchone()
        if not row:
            conn.execute("DELETE FROM auth_sessions WHERE token_hash = ? OR expires_at <= ?", (token_hash, now))
            return None
    return dict(row)


def delete_session(token: str) -> None:
    init_db()
    if not token:
        return
    with _connect() as conn:
        conn.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (_hash_session_token(token),))


def list_users() -> List[Dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, username, full_name, role, active, created_at FROM users ORDER BY role, username"
        ).fetchall()
    return [dict(r) for r in rows]


def add_user(username: str, password: str, full_name: str, role: str) -> Dict:
    init_db()
    ph = hash_password(password)
    with _connect() as conn:
        conn.execute(
            "INSERT INTO users (username, password_hash, full_name, role, active) VALUES (?, ?, ?, ?, 1)",
            (username.strip(), ph, full_name.strip(), role.strip()),
        )
        row = conn.execute("SELECT id, username, full_name, role, active FROM users WHERE username = ?", (username,)).fetchone()
    return dict(row) if row else {}


def update_user(user_id: int, full_name: Optional[str] = None, role: Optional[str] = None,
                active: Optional[int] = None, password: Optional[str] = None) -> Dict:
    init_db()
    with _connect() as conn:
        if full_name is not None:
            conn.execute("UPDATE users SET full_name = ? WHERE id = ?", (full_name.strip(), user_id))
        if role is not None:
            conn.execute("UPDATE users SET role = ? WHERE id = ?", (role.strip(), user_id))
        if active is not None:
            conn.execute("UPDATE users SET active = ? WHERE id = ?", (int(active), user_id))
        if password:
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), user_id))
        row = conn.execute("SELECT id, username, full_name, role, active FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else {}


def delete_user(user_id: int) -> bool:
    init_db()
    with _connect() as conn:
        conn.execute("DELETE FROM users WHERE id = ? AND role != 'admin'", (user_id,))
    return True


# =============================================================================
# EQUIPMENT PROFILES
# =============================================================================

def list_equipment_profiles() -> List[Dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, name, internal_length_ft, internal_width_ft, internal_height_ft, max_payload_kg, door_width_ft, door_height_ft, active, is_builtin, created_at FROM equipment_profiles ORDER BY is_builtin DESC, name"
        ).fetchall()
    return [dict(r) for r in rows]


def add_equipment_profile(name: str, length_ft: float, width_ft: float, height_ft: float,
                          max_payload_kg: int, door_width_ft: Optional[float] = None,
                          door_height_ft: Optional[float] = None) -> Dict:
    init_db()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO equipment_profiles (name, internal_length_ft, internal_width_ft, internal_height_ft, max_payload_kg, door_width_ft, door_height_ft, is_builtin)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (name.strip(), length_ft, width_ft, height_ft, max_payload_kg, door_width_ft, door_height_ft),
        )
        row = conn.execute("SELECT * FROM equipment_profiles WHERE name = ?", (name,)).fetchone()
    return dict(row) if row else {}


def update_equipment_profile(eq_id: int, **kwargs) -> Dict:
    init_db()
    allowed = {"name", "internal_length_ft", "internal_width_ft", "internal_height_ft",
                "max_payload_kg", "door_width_ft", "door_height_ft", "active"}
    with _connect() as conn:
        for key, val in kwargs.items():
            if key in allowed and val is not None:
                conn.execute(f"UPDATE equipment_profiles SET {key} = ? WHERE id = ? AND is_builtin = 0", (val, eq_id))
        row = conn.execute("SELECT * FROM equipment_profiles WHERE id = ?", (eq_id,)).fetchone()
    return dict(row) if row else {}


def delete_equipment_profile(eq_id: int) -> bool:
    init_db()
    with _connect() as conn:
        conn.execute("DELETE FROM equipment_profiles WHERE id = ? AND is_builtin = 0", (eq_id,))
    return True


# =============================================================================
# INVENTORY CRUD
# =============================================================================

def replace_inventory_records(records: List[dict], source_file: str) -> int:
    init_db()
    with _connect() as conn:
        conn.execute("DELETE FROM inventory_records")
        deduped_records = dedupe_inventory_records(records)
        rows = [
            (
                source_file,
                str(r.get("product_code", "")),
                str(r.get("product_text", "")),
                str(r["roll_id"]),
                str(r.get("lot", "")),
                str(r.get("order", "")),
                str(r["received_date"]),
                float(r["diameter_cm"]),
                float(r["width_cm"]),
                int(r["qty_rolls"]),
                float(r["weight_kg_per_roll"]),
                float(r.get("weight_total", 0.0)),
                str(r.get("weight_unit", "kg")),
            )
            for r in deduped_records
        ]
        conn.executemany(
            """
            INSERT INTO inventory_records (
                source_file, product_code, product_text, roll_id, lot, order_no,
                received_date, diameter_cm, width_cm, qty_rolls, weight_kg_per_roll,
                weight_total, weight_unit
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        _normalize_probable_inches_to_cm(conn)
        _merge_duplicate_inventory_records(conn)
        return len(rows)


def add_inventory_record(record: dict) -> Dict:
    init_db()
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO inventory_records (
                source_file, product_code, product_text, roll_id, lot, order_no,
                received_date, diameter_cm, width_cm, qty_rolls, weight_kg_per_roll,
                weight_total, weight_unit
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(record.get("source_file", "manual")),
                str(record.get("product_code", "")),
                str(record.get("product_text", record.get("roll_id", ""))),
                str(record["roll_id"]),
                str(record.get("lot", "")),
                str(record.get("order_no", "")),
                str(record["received_date"]),
                float(record["diameter_cm"]),
                float(record["width_cm"]),
                int(record["qty_rolls"]),
                float(record["weight_kg_per_roll"]),
                float(record.get("weight_total", float(record["weight_kg_per_roll"]) * int(record["qty_rolls"]))),
                str(record.get("weight_unit", "kg")),
            ),
        )
        row = conn.execute("SELECT * FROM inventory_records WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row) if row else {}


def update_inventory_record(record_id: int, record: dict) -> Dict:
    init_db()
    with _connect() as conn:
        conn.execute(
            """
            UPDATE inventory_records SET
                product_text=?, roll_id=?, lot=?, order_no=?, received_date=?,
                diameter_cm=?, width_cm=?, qty_rolls=?, weight_kg_per_roll=?, weight_unit=?
            WHERE id=?
            """,
            (
                str(record.get("product_text", "")),
                str(record["roll_id"]),
                str(record.get("lot", "")),
                str(record.get("order_no", "")),
                str(record["received_date"]),
                float(record["diameter_cm"]),
                float(record["width_cm"]),
                int(record["qty_rolls"]),
                float(record["weight_kg_per_roll"]),
                str(record.get("weight_unit", "kg")),
                record_id,
            ),
        )
        row = conn.execute("SELECT * FROM inventory_records WHERE id = ?", (record_id,)).fetchone()
    return dict(row) if row else {}


def delete_inventory_record(record_id: int) -> bool:
    init_db()
    with _connect() as conn:
        conn.execute("DELETE FROM inventory_records WHERE id = ?", (record_id,))
    return True


def get_inventory_records_full(limit: int = 2000) -> List[Dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT ir.id, ir.source_file, ir.product_code, ir.product_text, ir.roll_id,
                   ir.lot, ir.order_no, ir.received_date, ir.diameter_cm, ir.width_cm,
                   ir.qty_rolls, ir.weight_kg_per_roll, ir.weight_total, ir.weight_unit,
                   ir.created_at,
                   CAST((julianday('now') - julianday(ir.received_date)) AS INT) AS age_days,
                   COALESCE((
                       SELECT SUM(pr.qty_reserved) FROM plan_reservations pr
                       JOIN ready_to_ship_containers rts ON pr.ready_plan_id = rts.id AND rts.status='ready'
                       WHERE pr.roll_id = ir.roll_id
                   ), 0) AS qty_reserved
            FROM inventory_records ir
            ORDER BY ir.received_date ASC, ir.lot ASC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
    return [dict(r) for r in rows]


# =============================================================================
# REPORTS
# =============================================================================

def get_reports_summary() -> Dict:
    init_db()
    with _connect() as conn:
        inv = conn.execute(
            """
            SELECT COUNT(*) AS records, COALESCE(SUM(qty_rolls), 0) AS rolls,
                   COALESCE(SUM(weight_kg_per_roll * qty_rolls), 0) AS total_kg
            FROM inventory_records
            """
        ).fetchone()
        completed = conn.execute("SELECT COUNT(*) AS c FROM loaded_containers").fetchone()
        pending = conn.execute("SELECT COUNT(*) AS c FROM ready_to_ship_containers WHERE status='ready'").fetchone()
        ops = conn.execute("SELECT COUNT(*) AS c FROM operators WHERE active=1").fetchone()
        recent_loads = conn.execute(
            """
            SELECT date(created_at) AS day, COUNT(*) AS loads
            FROM loaded_containers
            WHERE created_at >= date('now', '-30 days')
            GROUP BY day ORDER BY day
            """
        ).fetchall()
        top_products = conn.execute(
            """
            SELECT COALESCE(NULLIF(product_code,''), roll_id) AS product_code,
                   SUM(qty_rolls) AS total_qty
            FROM inventory_records
            GROUP BY COALESCE(NULLIF(product_code,''), roll_id)
            ORDER BY total_qty DESC
            LIMIT 5
            """
        ).fetchall()
    return {
        "inventory": {
            "records": int(inv["records"] or 0),
            "total_rolls": int(inv["rolls"] or 0),
            "total_kg": round(float(inv["total_kg"] or 0), 2),
        },
        "completions": int(completed["c"] or 0),
        "pending_plans": int(pending["c"] or 0),
        "active_operators": int(ops["c"] or 0),
        "recent_loads": [{"day": r["day"], "loads": r["loads"]} for r in recent_loads],
        "top_products": [{"roll_id": r["product_code"], "qty": r["total_qty"]} for r in top_products],
    }


def get_daily_loads(days: int = 30) -> List[Dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT date(created_at) AS day,
                   COUNT(*) AS total_loads,
                   COUNT(DISTINCT operator_name) AS operators
            FROM loaded_containers
            WHERE created_at >= date('now', ?)
            GROUP BY day ORDER BY day ASC
            """,
            (f"-{days} days",),
        ).fetchall()
    return [dict(r) for r in rows]


# =============================================================================
# OPERATORS
# =============================================================================

def list_operators() -> List[Dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, operator_name, active, created_at FROM operators ORDER BY operator_name"
        ).fetchall()
    return [dict(r) for r in rows]


def add_or_update_operator(operator_name: str, pin: str, active: int = 1) -> Dict:
    init_db()
    name = (operator_name or "").strip()
    pin_val = (pin or "").strip()
    if not name:
        raise ValueError("operator_name is required")
    if not pin_val:
        raise ValueError("pin is required")
    with _connect() as conn:
        existing = _get_operator_by_pin_conn(conn, pin_val, active_only=False)
        pin_h = hash_pin(pin_val)
        if existing:
            conn.execute(
                "UPDATE operators SET operator_name = ?, active = ?, pin_hash = ? WHERE id = ?",
                (name, int(active), pin_h, int(existing["id"])),
            )
            row = conn.execute(
                "SELECT id, operator_name, active, created_at FROM operators WHERE id = ?",
                (int(existing["id"]),),
            ).fetchone()
        else:
            pin_marker = f"PIN-{secrets.token_hex(12)}"
            cur = conn.execute(
                "INSERT INTO operators (operator_name, pin, pin_hash, active) VALUES (?, ?, ?, ?)",
                (name, pin_marker, pin_h, int(active)),
            )
            row = conn.execute(
                "SELECT id, operator_name, active, created_at FROM operators WHERE id = ?",
                (int(cur.lastrowid),),
            ).fetchone()
    return dict(row) if row else {}


def delete_operator(operator_id: int) -> bool:
    init_db()
    with _connect() as conn:
        conn.execute("DELETE FROM operators WHERE id = ?", (operator_id,))
    return True


def _get_operator_by_pin_conn(conn: sqlite3.Connection, pin: str, active_only: bool = True) -> Optional[Dict]:
    pin_val = (pin or "").strip()
    if not pin_val:
        return None
    rows = conn.execute(
        "SELECT id, operator_name, pin, pin_hash, active, created_at FROM operators"
    ).fetchall()
    for row in rows:
        if active_only and not int(row["active"]):
            continue
        pin_hash = row["pin_hash"] or ""
        matched = False
        if pin_hash.startswith("legacy:"):
            matched = hmac.compare_digest(pin_hash.removeprefix("legacy:"), pin_val)
        elif pin_hash:
            matched = verify_pin(pin_val, pin_hash)
        elif row["pin"]:
            matched = hmac.compare_digest(str(row["pin"]), pin_val)
        if matched:
            if not pin_hash or pin_hash.startswith("legacy:"):
                conn.execute("UPDATE operators SET pin_hash = ?, pin = ? WHERE id = ?", (
                    hash_pin(pin_val),
                    f"PIN-{secrets.token_hex(12)}",
                    int(row["id"]),
                ))
            return {
                "id": row["id"],
                "operator_name": row["operator_name"],
                "active": row["active"],
                "created_at": row["created_at"],
            }
    return None


def get_operator_by_pin(pin: str) -> Optional[Dict]:
    init_db()
    with _connect() as conn:
        return _get_operator_by_pin_conn(conn, pin, active_only=True)


# =============================================================================
# INVENTORY HELPERS
# =============================================================================

def _inventory_dedupe_key(record: dict) -> Tuple[object, ...]:
    return (
        str(record.get("roll_id", "")).strip(),
        str(record.get("lot", "")).strip(),
        str(record.get("order", "")).strip(),
        str(record.get("received_date", "")).strip(),
        round(float(record.get("diameter_cm", 0.0)), 3),
        round(float(record.get("width_cm", 0.0)), 3),
        round(float(record.get("weight_kg_per_roll", 0.0)), 3),
        str(record.get("weight_unit", "kg")).strip().lower(),
    )


def dedupe_inventory_records(records: List[dict]) -> List[dict]:
    merged: Dict[Tuple[object, ...], dict] = {}
    for record in records:
        key = _inventory_dedupe_key(record)
        if key not in merged:
            copied = dict(record)
            copied["qty_rolls"] = int(copied.get("qty_rolls", 0))
            copied["weight_total"] = float(copied.get("weight_total", 0.0))
            merged[key] = copied
            continue
        target = merged[key]
        target["qty_rolls"] = int(target.get("qty_rolls", 0)) + int(record.get("qty_rolls", 0))
        target["weight_total"] = float(target.get("weight_total", 0.0)) + float(record.get("weight_total", 0.0))
    return list(merged.values())


def create_plan_reservations(ready_plan_id: int, required_products: List[Dict]) -> None:
    init_db()
    with _connect() as conn:
        for p in required_products:
            roll_id = p.get("product") or p.get("roll_id", "")
            qty = int(p.get("qty_required", 0))
            if roll_id and qty > 0:
                conn.execute(
                    "INSERT INTO plan_reservations (ready_plan_id, roll_id, qty_reserved) VALUES (?, ?, ?)",
                    (ready_plan_id, roll_id, qty),
                )
        conn.commit()


def delete_plan_reservations(ready_plan_id: int) -> None:
    init_db()
    with _connect() as conn:
        conn.execute("DELETE FROM plan_reservations WHERE ready_plan_id = ?", (ready_plan_id,))
        conn.commit()


def delete_ready_plan(plan_id: int) -> bool:
    init_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT id FROM ready_to_ship_containers WHERE id = ? AND status = 'ready'", (plan_id,)
        ).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM plan_reservations WHERE ready_plan_id = ?", (plan_id,))
        conn.execute("DELETE FROM ready_to_ship_containers WHERE id = ?", (plan_id,))
        conn.commit()
    return True


def load_inventory_rollitems() -> List[RollItem]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT ir.roll_id, ir.diameter_cm, ir.width_cm, ir.weight_kg_per_roll, ir.received_date,
                   SUM(ir.qty_rolls) - COALESCE((
                       SELECT SUM(pr.qty_reserved) FROM plan_reservations pr
                       JOIN ready_to_ship_containers rts ON pr.ready_plan_id = rts.id AND rts.status='ready'
                       WHERE pr.roll_id = ir.roll_id
                   ), 0) AS qty_rolls
            FROM inventory_records ir
            GROUP BY ir.roll_id, ir.diameter_cm, ir.width_cm, ir.weight_kg_per_roll, ir.received_date
            HAVING qty_rolls > 0
            ORDER BY ir.received_date ASC
            """
        ).fetchall()
    items: List[RollItem] = []
    for r in rows:
        items.append(
            RollItem(
                roll_id=str(r["roll_id"]),
                diameter_cm=float(r["diameter_cm"]),
                width_cm=float(r["width_cm"]),
                weight_kg=int(round(float(r["weight_kg_per_roll"]))),
                received_date=_parse_date_iso(str(r["received_date"])),
                qty=int(r["qty_rolls"]),
                stackable=True,
                max_stack=3,
            )
        )
    return items


def get_inventory_summary() -> Dict:
    init_db()
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS records_count, COALESCE(SUM(qty_rolls), 0) AS total_rolls,
                   MIN(weight_kg_per_roll) AS min_kg, AVG(weight_kg_per_roll) AS avg_kg,
                   MAX(weight_kg_per_roll) AS max_kg, MIN(diameter_cm) AS min_diam_cm,
                   AVG(diameter_cm) AS avg_diam_cm, MAX(diameter_cm) AS max_diam_cm,
                   MIN(width_cm) AS min_width_cm, AVG(width_cm) AS avg_width_cm,
                   MAX(width_cm) AS max_width_cm, MAX(source_file) AS source_file
            FROM inventory_records
            """
        ).fetchone()
    if row is None or not row["records_count"]:
        return {
            "records_count": 0, "total_rolls": 0, "source_file": None,
            "inventory_stats": {"min_weight_kg": 0, "avg_weight_kg": 0.0, "max_weight_kg": 0},
            "dimension_stats_cm": {
                "min_diameter_cm": 0.0, "avg_diameter_cm": 0.0, "max_diameter_cm": 0.0,
                "min_width_cm": 0.0, "avg_width_cm": 0.0, "max_width_cm": 0.0,
            },
            "validation": {"suspicious_weight_records": 0, "suspicious_dimension_records": 0},
        }
    summary = {
        "records_count": int(row["records_count"] or 0),
        "total_rolls": int(row["total_rolls"] or 0),
        "source_file": row["source_file"],
        "inventory_stats": {
            "min_weight_kg": round(float(row["min_kg"] or 0.0), 2),
            "avg_weight_kg": round(float(row["avg_kg"] or 0.0), 2),
            "max_weight_kg": round(float(row["max_kg"] or 0.0), 2),
        },
        "dimension_stats_cm": {
            "min_diameter_cm": round(float(row["min_diam_cm"] or 0.0), 2),
            "avg_diameter_cm": round(float(row["avg_diam_cm"] or 0.0), 2),
            "max_diameter_cm": round(float(row["max_diam_cm"] or 0.0), 2),
            "min_width_cm": round(float(row["min_width_cm"] or 0.0), 2),
            "avg_width_cm": round(float(row["avg_width_cm"] or 0.0), 2),
            "max_width_cm": round(float(row["max_width_cm"] or 0.0), 2),
        },
        "database_path": str(DB_PATH),
    }
    summary["validation"] = validate_inventory_records()
    return summary


def validate_inventory_records() -> Dict:
    init_db()
    with _connect() as conn:
        suspicious_weight = conn.execute(
            "SELECT COUNT(*) AS c FROM inventory_records WHERE weight_kg_per_roll < 100 OR weight_kg_per_roll > 4000"
        ).fetchone()["c"]
        suspicious_dims = conn.execute(
            "SELECT COUNT(*) AS c FROM inventory_records WHERE diameter_cm < 20 OR diameter_cm > 250 OR width_cm < 20 OR width_cm > 250"
        ).fetchone()["c"]
        duplicate_groups = conn.execute(
            """
            SELECT COUNT(*) AS c FROM (
                SELECT 1 FROM inventory_records
                GROUP BY roll_id, lot, order_no, received_date, diameter_cm, width_cm, weight_kg_per_roll, weight_unit
                HAVING COUNT(*) > 1
            )
            """
        ).fetchone()["c"]
    return {
        "suspicious_weight_records": int(suspicious_weight or 0),
        "suspicious_dimension_records": int(suspicious_dims or 0),
        "duplicate_inventory_groups": int(duplicate_groups or 0),
    }


def get_inventory_rows_xls_view(limit: int = 2000) -> List[Dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, product_text AS produit, lot, order_no AS commande,
                   received_date AS date_entree,
                   CAST((julianday('now') - julianday(received_date)) AS INT) AS age,
                   qty_rolls AS quantite,
                   ROUND(weight_kg_per_roll * qty_rolls, 2) AS poids,
                   UPPER(COALESCE(weight_unit, 'KG')) AS poids_unite,
                   ROUND(diameter_cm, 2) AS diametre_cm,
                   ROUND(width_cm, 2) AS format_cm
            FROM inventory_records
            ORDER BY received_date ASC, lot ASC, order_no ASC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
    return [dict(r) for r in rows]


def search_inventory_rows_xls_view(query: str, limit: int = 500) -> List[Dict]:
    init_db()
    q = f"%{(query or '').strip()}%"
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, product_text AS produit, lot, order_no AS commande,
                   received_date AS date_entree,
                   CAST((julianday('now') - julianday(received_date)) AS INT) AS age,
                   qty_rolls AS quantite,
                   ROUND(weight_kg_per_roll * qty_rolls, 2) AS poids,
                   UPPER(COALESCE(weight_unit, 'KG')) AS poids_unite,
                   ROUND(diameter_cm, 2) AS diametre_cm,
                   ROUND(width_cm, 2) AS format_cm
            FROM inventory_records
            WHERE product_text LIKE ? OR roll_id LIKE ? OR lot LIKE ? OR order_no LIKE ?
            ORDER BY received_date ASC, lot ASC, order_no ASC
            LIMIT ?
            """,
            (q, q, q, q, max(1, int(limit))),
        ).fetchall()
    return [dict(r) for r in rows]


# =============================================================================
# LOADING COMPLETION / HISTORY
# =============================================================================

def consume_inventory_for_completed_loading(
    container_number: str, operator_name: str, operator_pin: str,
    started_at: str, finished_at: str, required_products: List[Dict],
    loading_sheet: str = "", equipment: str = "", ready_plan_id: Optional[int] = None,
    placed_rolls: Optional[List[Dict]] = None, equipment_dimensions: Optional[Dict] = None,
) -> Dict:
    init_db()
    if not container_number.strip():
        raise ValueError("container_number is required")
    if not operator_name.strip():
        raise ValueError("operator_name is required")
    if not operator_pin.strip():
        raise ValueError("operator_pin is required")
    if not required_products:
        raise ValueError("required_products is empty")

    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            consumed_rows: List[Dict] = []
            for item in required_products:
                product = str(item.get("product", "")).strip()
                qty_needed = int(item.get("qty_required", 0))
                if not product or qty_needed <= 0:
                    continue
                rows = conn.execute(
                    "SELECT id, qty_rolls FROM inventory_records WHERE roll_id = ? ORDER BY received_date ASC, id ASC",
                    (product,),
                ).fetchall()
                available = sum(int(r["qty_rolls"]) for r in rows)
                if available < qty_needed:
                    raise ValueError(f"Insufficient inventory for {product}: required={qty_needed}, available={available}")
                remaining_to_consume = qty_needed
                for r in rows:
                    if remaining_to_consume <= 0:
                        break
                    row_id, row_qty = int(r["id"]), int(r["qty_rolls"])
                    take = min(row_qty, remaining_to_consume)
                    new_qty = row_qty - take
                    if new_qty == 0:
                        conn.execute("DELETE FROM inventory_records WHERE id = ?", (row_id,))
                    else:
                        conn.execute("UPDATE inventory_records SET qty_rolls = ? WHERE id = ?", (new_qty, row_id))
                    remaining_to_consume -= take
                consumed_rows.append({"product": product, "qty_consumed": qty_needed})

            conn.execute(
                """
                INSERT INTO loading_completions (container_number, operator_name, operator_pin, started_at, finished_at, required_products_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (container_number.strip(), operator_name.strip(), operator_pin.strip(), started_at or "", finished_at or "", json.dumps(required_products)),
            )
            conn.execute(
                """
                INSERT INTO loaded_containers (ready_plan_id, equipment, container_number, operator_name, operator_pin, started_at, finished_at, loading_sheet, required_products_json, placed_rolls_json, equipment_dimensions_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(ready_plan_id) if ready_plan_id is not None else None,
                    equipment or "", container_number.strip(), operator_name.strip(), operator_pin.strip(),
                    started_at or "", finished_at or "", loading_sheet or "", json.dumps(required_products),
                    json.dumps(placed_rolls if placed_rolls else []),
                    json.dumps(equipment_dimensions if equipment_dimensions else {}),
                ),
            )
            if ready_plan_id is not None:
                conn.execute("UPDATE ready_to_ship_containers SET status='loaded' WHERE id = ?", (int(ready_plan_id),))
                conn.execute("DELETE FROM plan_reservations WHERE ready_plan_id = ?", (int(ready_plan_id),))
            conn.commit()
            return {"container_number": container_number.strip(), "consumed": consumed_rows}
        except Exception:
            conn.rollback()
            raise


def list_loaded_containers(limit: int = 500) -> List[Dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, ready_plan_id, equipment, container_number, operator_name,
                   started_at, finished_at, loading_sheet, required_products_json,
                   placed_rolls_json, equipment_dimensions_json, created_at
            FROM loaded_containers ORDER BY id DESC LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
    return [dict(r) for r in rows]


def save_ready_to_ship_plans(equipment: str, plans: List[Dict]) -> List[Dict]:
    init_db()
    saved: List[Dict] = []
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for p in plans:
                cnum = p.get("container_number")
                cur = conn.execute(
                    """
                    INSERT INTO ready_to_ship_containers
                        (equipment, planned_container_number, loading_sheet, required_products_json, placed_rolls_json, equipment_dimensions_json, status)
                    VALUES (?, ?, ?, ?, ?, ?, 'pending_review')
                    """,
                    (
                        str(equipment or ""),
                        str(cnum) if cnum is not None else None,
                        str(p.get("loading_sheet", "")),
                        json.dumps(p.get("required_products", [])),
                        json.dumps(p.get("placed_rolls", [])),
                        json.dumps(p.get("equipment_dimensions", {})),
                    ),
                )
                ready_plan_id = int(cur.lastrowid)
                for product in p.get("required_products", []):
                    roll_id = product.get("product") or product.get("roll_id", "")
                    qty = int(product.get("qty_required", 0))
                    if roll_id and qty > 0:
                        conn.execute(
                            "INSERT INTO plan_reservations (ready_plan_id, roll_id, qty_reserved) VALUES (?, ?, ?)",
                            (ready_plan_id, str(roll_id), qty),
                        )
                saved.append({"ready_plan_id": ready_plan_id, "container_number": cnum})
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return saved


def list_ready_to_ship_containers(limit: int = 500) -> List[Dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, equipment, planned_container_number, status, created_at,
                   loading_sheet, required_products_json, placed_rolls_json, equipment_dimensions_json,
                   COALESCE(admin_notes,'') AS admin_notes
            FROM ready_to_ship_containers WHERE status = 'ready'
            ORDER BY id DESC LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
    return [dict(r) for r in rows]


def list_pending_review_plans(limit: int = 200) -> List[Dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, equipment, planned_container_number, status, created_at,
                   loading_sheet, required_products_json, placed_rolls_json, equipment_dimensions_json,
                   COALESCE(admin_notes,'') AS admin_notes
            FROM ready_to_ship_containers WHERE status = 'pending_review'
            ORDER BY id ASC LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
    return [dict(r) for r in rows]


def get_ready_plan_full(plan_id: int) -> Optional[Dict]:
    init_db()
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT id, equipment, planned_container_number, status, created_at,
                   loading_sheet, required_products_json, placed_rolls_json, equipment_dimensions_json,
                   COALESCE(admin_notes,'') AS admin_notes
            FROM ready_to_ship_containers WHERE id = ? AND status IN ('ready','pending_review')
            """,
            (int(plan_id),),
        ).fetchone()
    return dict(row) if row else None


def confirm_ready_plan(plan_id: int) -> bool:
    init_db()
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE ready_to_ship_containers SET status='ready' WHERE id=? AND status='pending_review'",
            (int(plan_id),),
        )
        conn.commit()
        return cur.rowcount > 0


def update_ready_plan_notes(plan_id: int, admin_notes: str) -> None:
    init_db()
    with _connect() as conn:
        conn.execute(
            "UPDATE ready_to_ship_containers SET admin_notes=? WHERE id=?",
            (str(admin_notes), int(plan_id)),
        )
        conn.commit()


# =============================================================================
# INTERNAL HELPERS
# =============================================================================

def _normalize_probable_inches_to_cm(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        UPDATE inventory_records SET diameter_cm = diameter_cm * 2.54, width_cm = width_cm * 2.54
        WHERE diameter_cm > 0 AND diameter_cm <= 70 AND width_cm > 0 AND width_cm <= 70
          AND (product_text LIKE '%-%-%' OR product_text LIKE '% IN%')
        """
    )
    conn.execute(
        """
        UPDATE inventory_records SET diameter_cm = diameter_cm * 2.54
        WHERE diameter_cm > 0 AND diameter_cm <= 70 AND width_cm > 70
          AND (product_text LIKE '%-%-%' OR product_text LIKE '% IN%')
        """
    )
    conn.execute(
        """
        UPDATE inventory_records SET width_cm = width_cm * 2.54
        WHERE width_cm > 0 AND width_cm <= 70 AND diameter_cm > 70
          AND (product_text LIKE '%-%-%' OR product_text LIKE '% IN%')
        """
    )


def _merge_duplicate_inventory_records(conn: sqlite3.Connection) -> None:
    duplicate_keys = conn.execute(
        """
        SELECT roll_id, lot, order_no, received_date, diameter_cm, width_cm, weight_kg_per_roll, weight_unit,
               MIN(id) AS keep_id, SUM(qty_rolls) AS merged_qty,
               SUM(COALESCE(weight_total, 0)) AS merged_weight_total, COUNT(*) AS row_count
        FROM inventory_records
        GROUP BY roll_id, lot, order_no, received_date, diameter_cm, width_cm, weight_kg_per_roll, weight_unit
        HAVING COUNT(*) > 1
        """
    ).fetchall()
    for row in duplicate_keys:
        keep_id = int(row["keep_id"])
        conn.execute(
            "UPDATE inventory_records SET qty_rolls = ?, weight_total = ? WHERE id = ?",
            (int(row["merged_qty"] or 0), float(row["merged_weight_total"] or 0.0), keep_id),
        )
        conn.execute(
            """
            DELETE FROM inventory_records WHERE id <> ?
              AND roll_id = ? AND COALESCE(lot,'') = COALESCE(?,'') AND COALESCE(order_no,'') = COALESCE(?,'')
              AND received_date = ? AND diameter_cm = ? AND width_cm = ?
              AND weight_kg_per_roll = ? AND COALESCE(weight_unit,'') = COALESCE(?,'')
            """,
            (keep_id, row["roll_id"], row["lot"], row["order_no"], row["received_date"],
             row["diameter_cm"], row["width_cm"], row["weight_kg_per_roll"], row["weight_unit"]),
        )


def _parse_date_iso(value: str) -> date:
    return date.fromisoformat(value)
