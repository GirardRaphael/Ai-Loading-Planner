"""Smart Inventory QR — tag registry, stock movements and transaction history.

The QR payload deliberately carries *only* a short identifier (``LP-0001``).
Every attribute of the product — description, dimensions, weight, stock — stays
in SQLite, so reprinting a label is never required when the data changes.

A tag points at a stable business key (roll_id + lot + order_no) rather than at
an ``inventory_records`` row id, because a full inventory re-import deletes and
recreates those rows. The tag therefore survives re-imports.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

from core.database import _connect, init_db

CODE_PREFIX = "LP"
CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9._\-]{0,63}$")
_SEQ_PATTERN = re.compile(rf"^{CODE_PREFIX}-(\d+)$")

MOVEMENT_TYPES = ("IN", "OUT")


class QRError(ValueError):
    """Business-rule violation (unknown tag, insufficient stock, bad quantity)."""


# =============================================================================
# SCHEMA
# =============================================================================

def init_qr_schema() -> None:
    init_db()
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS qr_tags (
                code TEXT PRIMARY KEY,
                roll_id TEXT NOT NULL,
                lot TEXT NOT NULL DEFAULT '',
                order_no TEXT NOT NULL DEFAULT '',
                label TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT '',
                diameter_cm REAL NOT NULL DEFAULT 0,
                width_cm REAL NOT NULL DEFAULT 0,
                weight_kg_per_roll REAL NOT NULL DEFAULT 0,
                weight_unit TEXT NOT NULL DEFAULT 'kg',
                received_date TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS ux_qr_tags_business_key
            ON qr_tags (roll_id, lot, order_no)
            """
        )

        # An optional second identifier: the 1D barcode already printed on a
        # supplier label. Scanning it resolves to the very same tag.
        try:
            conn.execute("ALTER TABLE qr_tags ADD COLUMN barcode TEXT NOT NULL DEFAULT ''")
        except Exception:
            pass  # column already exists
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS ux_qr_tags_barcode
            ON qr_tags (barcode) WHERE barcode <> ''
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS stock_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL DEFAULT '',
                roll_id TEXT NOT NULL,
                lot TEXT NOT NULL DEFAULT '',
                order_no TEXT NOT NULL DEFAULT '',
                type TEXT NOT NULL CHECK (type IN ('IN','OUT')),
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                qty_before INTEGER NOT NULL DEFAULT 0,
                qty_after INTEGER NOT NULL DEFAULT 0,
                operator_name TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_stock_tx_code ON stock_transactions(code)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_stock_tx_created ON stock_transactions(created_at)")


# =============================================================================
# CODE HELPERS
# =============================================================================

def normalize_code(raw: str) -> str:
    """Turn whatever the camera decoded into a canonical tag code.

    Tolerates leading/trailing whitespace, lowercase, and payloads that arrive
    wrapped in a URL (``https://host/qr/LP-0007``) so a label printed by another
    tool still resolves.
    """
    value = str(raw or "").strip()
    if not value:
        return ""
    value = value.split("?", 1)[0].split("#", 1)[0]
    if "/" in value:
        value = [part for part in value.split("/") if part][-1] if value.strip("/") else ""
    return value.strip().upper()


def is_valid_code(code: str) -> bool:
    return bool(code) and bool(CODE_PATTERN.match(code))


def normalize_barcode(raw: str) -> str:
    """A linear barcode is taken literally — only surrounding whitespace is trimmed."""
    return str(raw or "").strip()


def resolve_scan(payload: str) -> Optional[str]:
    """Map any scanned payload to a tag code.

    Tried in order: the tag's own code (QR or its Code 128 twin), a linked
    supplier barcode, then the normalized/URL-unwrapped form. Returns None when
    nothing in the registry matches.
    """
    raw = normalize_barcode(payload)
    if not raw:
        return None

    with _connect() as conn:
        row = conn.execute("SELECT code FROM qr_tags WHERE code = ?", (raw.upper(),)).fetchone()
        if row:
            return str(row["code"])

        row = conn.execute("SELECT code FROM qr_tags WHERE barcode = ? AND barcode <> ''", (raw,)).fetchone()
        if row:
            return str(row["code"])

        normalized = normalize_code(raw)
        if normalized and normalized != raw.upper():
            row = conn.execute("SELECT code FROM qr_tags WHERE code = ?", (normalized,)).fetchone()
            if row:
                return str(row["code"])
    return None


def _next_code(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT code FROM qr_tags").fetchall()
    highest = 0
    for row in rows:
        match = _SEQ_PATTERN.match(str(row["code"]))
        if match:
            highest = max(highest, int(match.group(1)))
    return f"{CODE_PREFIX}-{highest + 1:04d}"


def _business_key(record: Dict) -> Tuple[str, str, str]:
    return (
        str(record.get("roll_id", "") or "").strip(),
        str(record.get("lot", "") or "").strip(),
        str(record.get("order_no", "") or "").strip(),
    )


# =============================================================================
# TAGS
# =============================================================================

def _tag_row_to_dict(row: sqlite3.Row) -> Dict:
    tag = dict(row)
    tag["diameter_cm"] = round(float(tag.get("diameter_cm") or 0.0), 2)
    tag["width_cm"] = round(float(tag.get("width_cm") or 0.0), 2)
    tag["weight_kg_per_roll"] = round(float(tag.get("weight_kg_per_roll") or 0.0), 2)
    tag["barcode"] = str(tag.get("barcode") or "")
    return tag


def _stock_rows(conn: sqlite3.Connection, roll_id: str, lot: str, order_no: str) -> List[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, qty_rolls, received_date, weight_kg_per_roll, weight_unit,
               diameter_cm, width_cm, product_text
        FROM inventory_records
        WHERE roll_id = ?
          AND COALESCE(lot, '') = ?
          AND COALESCE(order_no, '') = ?
        ORDER BY received_date ASC, id ASC
        """,
        (roll_id, lot, order_no),
    ).fetchall()


def _reserved_qty(conn: sqlite3.Connection, roll_id: str) -> int:
    row = conn.execute(
        """
        SELECT COALESCE(SUM(pr.qty_reserved), 0) AS reserved
        FROM plan_reservations pr
        JOIN ready_to_ship_containers rts ON pr.ready_plan_id = rts.id AND rts.status = 'ready'
        WHERE pr.roll_id = ?
        """,
        (roll_id,),
    ).fetchone()
    return int(row["reserved"] or 0)


def sync_tags_from_inventory() -> Dict:
    """Mint one QR tag per untagged (roll_id, lot, order_no) group.

    Idempotent: running it twice creates nothing the second time.
    """
    init_qr_schema()
    created: List[Dict] = []
    with _connect() as conn:
        groups = conn.execute(
            """
            SELECT roll_id,
                   COALESCE(lot, '')      AS lot,
                   COALESCE(order_no, '') AS order_no,
                   MAX(product_text)      AS product_text,
                   MAX(product_code)      AS product_code,
                   AVG(diameter_cm)       AS diameter_cm,
                   AVG(width_cm)          AS width_cm,
                   AVG(weight_kg_per_roll) AS weight_kg_per_roll,
                   MAX(COALESCE(weight_unit, 'kg')) AS weight_unit,
                   MIN(received_date)     AS received_date
            FROM inventory_records
            GROUP BY roll_id, COALESCE(lot, ''), COALESCE(order_no, '')
            ORDER BY MIN(received_date) ASC, roll_id ASC
            """
        ).fetchall()

        for group in groups:
            roll_id = str(group["roll_id"] or "").strip()
            if not roll_id:
                continue
            lot = str(group["lot"] or "").strip()
            order_no = str(group["order_no"] or "").strip()
            existing = conn.execute(
                "SELECT code FROM qr_tags WHERE roll_id = ? AND lot = ? AND order_no = ?",
                (roll_id, lot, order_no),
            ).fetchone()
            if existing:
                continue
            code = _next_code(conn)
            conn.execute(
                """
                INSERT INTO qr_tags (code, roll_id, lot, order_no, label, category,
                                     diameter_cm, width_cm, weight_kg_per_roll, weight_unit, received_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    code, roll_id, lot, order_no,
                    str(group["product_text"] or roll_id),
                    str(group["product_code"] or ""),
                    float(group["diameter_cm"] or 0.0),
                    float(group["width_cm"] or 0.0),
                    float(group["weight_kg_per_roll"] or 0.0),
                    str(group["weight_unit"] or "kg"),
                    str(group["received_date"] or date.today().isoformat()),
                ),
            )
            created.append({"code": code, "roll_id": roll_id, "lot": lot, "order_no": order_no})

        total = conn.execute("SELECT COUNT(*) AS c FROM qr_tags").fetchone()["c"]
    return {"created": created, "created_count": len(created), "total_tags": int(total or 0)}


def create_tag(roll_id: str, lot: str = "", order_no: str = "", label: str = "",
               category: str = "", diameter_cm: float = 0.0, width_cm: float = 0.0,
               weight_kg_per_roll: float = 0.0, weight_unit: str = "kg",
               received_date: str = "", code: str = "", barcode: str = "") -> Dict:
    init_qr_schema()
    roll_id = str(roll_id or "").strip()
    if not roll_id:
        raise QRError("roll_id is required")
    lot = str(lot or "").strip()
    order_no = str(order_no or "").strip()

    with _connect() as conn:
        existing = conn.execute(
            "SELECT * FROM qr_tags WHERE roll_id = ? AND lot = ? AND order_no = ?",
            (roll_id, lot, order_no),
        ).fetchone()
        if existing:
            return _tag_row_to_dict(existing)

        wanted = normalize_code(code)
        if wanted:
            if not is_valid_code(wanted):
                raise QRError(f"Invalid QR code format: {code}")
            if conn.execute("SELECT 1 FROM qr_tags WHERE code = ?", (wanted,)).fetchone():
                raise QRError(f"QR code {wanted} already exists")
        else:
            wanted = _next_code(conn)

        conn.execute(
            """
            INSERT INTO qr_tags (code, roll_id, lot, order_no, label, category,
                                 diameter_cm, width_cm, weight_kg_per_roll, weight_unit, received_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                wanted, roll_id, lot, order_no, str(label or roll_id), str(category or ""),
                float(diameter_cm or 0.0), float(width_cm or 0.0), float(weight_kg_per_roll or 0.0),
                str(weight_unit or "kg"), str(received_date or date.today().isoformat()),
            ),
        )
        row = conn.execute("SELECT * FROM qr_tags WHERE code = ?", (wanted,)).fetchone()

    tag = _tag_row_to_dict(row)
    if normalize_barcode(barcode):
        tag = link_barcode(tag["code"], barcode)
    return tag


def delete_tag(code: str) -> bool:
    init_qr_schema()
    normalized = normalize_code(code)
    with _connect() as conn:
        cur = conn.execute("DELETE FROM qr_tags WHERE code = ?", (normalized,))
    return cur.rowcount > 0


def link_barcode(code: str, barcode: str) -> Dict:
    """Attach a scanned 1D barcode (supplier label) to an existing tag."""
    init_qr_schema()
    normalized = resolve_scan(code) or normalize_code(code)
    value = normalize_barcode(barcode)
    if not value:
        raise QRError("Barcode value is required")
    if len(value) > 64:
        raise QRError("Barcode value is too long (64 characters maximum)")

    with _connect() as conn:
        target = conn.execute("SELECT * FROM qr_tags WHERE code = ?", (normalized,)).fetchone()
        if not target:
            raise QRError(f"Unknown QR code: {normalized}")
        if value.upper() == str(target["code"]).upper():
            raise QRError("That value is already this tag's own code")

        clash = conn.execute(
            "SELECT code FROM qr_tags WHERE barcode = ? AND code <> ?", (value, normalized)
        ).fetchone()
        if clash:
            raise QRError(f"Barcode {value} is already linked to {clash['code']}")

        owner = conn.execute("SELECT code FROM qr_tags WHERE code = ?", (value.upper(),)).fetchone()
        if owner:
            raise QRError(f"{value} is already the tag code of {owner['code']}; it cannot also be a linked barcode")

        conn.execute("UPDATE qr_tags SET barcode = ? WHERE code = ?", (value, normalized))
        row = conn.execute("SELECT * FROM qr_tags WHERE code = ?", (normalized,)).fetchone()
    return _tag_row_to_dict(row)


def unlink_barcode(code: str) -> Dict:
    init_qr_schema()
    normalized = resolve_scan(code) or normalize_code(code)
    with _connect() as conn:
        target = conn.execute("SELECT code FROM qr_tags WHERE code = ?", (normalized,)).fetchone()
        if not target:
            raise QRError(f"Unknown QR code: {normalized}")
        conn.execute("UPDATE qr_tags SET barcode = '' WHERE code = ?", (normalized,))
        row = conn.execute("SELECT * FROM qr_tags WHERE code = ?", (normalized,)).fetchone()
    return _tag_row_to_dict(row)


def get_tag(code: str) -> Optional[Dict]:
    init_qr_schema()
    normalized = normalize_code(code)
    if not normalized:
        return None
    with _connect() as conn:
        row = conn.execute("SELECT * FROM qr_tags WHERE code = ?", (normalized,)).fetchone()
    return _tag_row_to_dict(row) if row else None


def list_tags(limit: int = 500) -> List[Dict]:
    """Every tag with its live stock level, oldest inventory first."""
    init_qr_schema()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT t.*,
                   COALESCE((
                       SELECT SUM(ir.qty_rolls) FROM inventory_records ir
                       WHERE ir.roll_id = t.roll_id
                         AND COALESCE(ir.lot, '') = t.lot
                         AND COALESCE(ir.order_no, '') = t.order_no
                   ), 0) AS stock,
                   (
                       SELECT MAX(st.created_at) FROM stock_transactions st WHERE st.code = t.code
                   ) AS last_movement_at
            FROM qr_tags t
            ORDER BY t.received_date ASC, t.code ASC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()

    tags = []
    for row in rows:
        tag = _tag_row_to_dict(row)
        tag["stock"] = int(row["stock"] or 0)
        tag["last_movement_at"] = row["last_movement_at"]
        tags.append(tag)
    return tags


# =============================================================================
# LOOKUP (camera scan → product sheet)
# =============================================================================

def lookup(code: str, history_limit: int = 5) -> Dict:
    """Resolve a scanned payload to a product sheet.

    Never raises for an unknown code — the caller shows "product not found",
    which is the documented behaviour for an unregistered QR.
    """
    init_qr_schema()
    scanned = normalize_barcode(code)
    if not scanned:
        return {"found": False, "code": "", "scanned": "", "reason": "empty_code"}

    normalized = resolve_scan(scanned)
    if not normalized:
        return {
            "found": False,
            "code": normalize_code(scanned) or scanned,
            "scanned": scanned,
            "reason": "unknown_code",
        }

    with _connect() as conn:
        row = conn.execute("SELECT * FROM qr_tags WHERE code = ?", (normalized,)).fetchone()
        if not row:
            return {"found": False, "code": normalized, "scanned": scanned, "reason": "unknown_code"}

        tag = _tag_row_to_dict(row)
        stock_rows = _stock_rows(conn, tag["roll_id"], tag["lot"], tag["order_no"])
        stock = sum(int(r["qty_rolls"] or 0) for r in stock_rows)
        reserved = _reserved_qty(conn, tag["roll_id"])

        history = conn.execute(
            """
            SELECT id, code, type, quantity, qty_before, qty_after, operator_name, note, created_at
            FROM stock_transactions WHERE code = ?
            ORDER BY id DESC LIMIT ?
            """,
            (normalized, max(1, int(history_limit))),
        ).fetchall()

        batches = [
            {
                "record_id": int(r["id"]),
                "qty_rolls": int(r["qty_rolls"] or 0),
                "received_date": r["received_date"],
                "weight_kg_per_roll": round(float(r["weight_kg_per_roll"] or 0.0), 2),
            }
            for r in stock_rows
        ]

    tag["stock"] = stock
    tag["reserved"] = reserved
    tag["available"] = max(0, stock - reserved)
    tag["total_weight_kg"] = round(stock * tag["weight_kg_per_roll"], 2)
    tag["in_stock"] = stock > 0
    return {
        "found": True,
        "code": normalized,
        "scanned": scanned,
        "matched_by": "barcode" if scanned == tag.get("barcode") and tag.get("barcode") else "code",
        "product": tag,
        "batches": batches,
        "transactions": [dict(h) for h in history],
        "scanned_at": datetime.now().isoformat(timespec="seconds"),
    }


# =============================================================================
# STOCK MOVEMENTS
# =============================================================================

def apply_movement(code: str, movement_type: str, quantity: int,
                   operator_name: str = "", note: str = "") -> Dict:
    """Apply an IN/OUT movement atomically and journal it.

    Rules enforced here (never in the UI alone):
      * quantity must be a strictly positive integer;
      * an OUT can never drive the stock below zero;
      * every accepted movement writes exactly one transaction row.
    """
    init_qr_schema()

    if not normalize_barcode(code):
        raise QRError("QR code is required")
    normalized = resolve_scan(code)
    if not normalized:
        raise QRError(f"Unknown QR code: {normalize_code(code) or code}")

    mtype = str(movement_type or "").strip().upper()
    if mtype not in MOVEMENT_TYPES:
        raise QRError("Movement type must be IN or OUT")

    try:
        qty = int(quantity)
    except (TypeError, ValueError):
        raise QRError("Quantity must be a whole number")
    if qty <= 0:
        raise QRError("Quantity must be greater than zero")

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")

        tag_row = conn.execute("SELECT * FROM qr_tags WHERE code = ?", (normalized,)).fetchone()
        if not tag_row:
            raise QRError(f"Unknown QR code: {normalized}")
        tag = _tag_row_to_dict(tag_row)

        rows = _stock_rows(conn, tag["roll_id"], tag["lot"], tag["order_no"])
        qty_before = sum(int(r["qty_rolls"] or 0) for r in rows)

        if mtype == "OUT":
            if qty_before < qty:
                raise QRError(
                    f"Insufficient stock for {normalized}: requested {qty}, available {qty_before}"
                )
            remaining = qty
            for r in rows:  # FIFO — consume the oldest batch first
                if remaining <= 0:
                    break
                row_qty = int(r["qty_rolls"] or 0)
                take = min(row_qty, remaining)
                new_qty = row_qty - take
                if new_qty == 0:
                    conn.execute("DELETE FROM inventory_records WHERE id = ?", (int(r["id"]),))
                else:
                    conn.execute(
                        "UPDATE inventory_records SET qty_rolls = ?, weight_total = ? WHERE id = ?",
                        (new_qty, round(new_qty * float(r["weight_kg_per_roll"] or 0.0), 2), int(r["id"])),
                    )
                remaining -= take
        else:  # IN
            if rows:
                newest = rows[-1]
                new_qty = int(newest["qty_rolls"] or 0) + qty
                conn.execute(
                    "UPDATE inventory_records SET qty_rolls = ?, weight_total = ? WHERE id = ?",
                    (new_qty, round(new_qty * float(newest["weight_kg_per_roll"] or 0.0), 2), int(newest["id"])),
                )
            else:
                # The batch was fully consumed earlier — rebuild it from the tag snapshot.
                conn.execute(
                    """
                    INSERT INTO inventory_records (
                        source_file, product_code, product_text, roll_id, lot, order_no,
                        received_date, diameter_cm, width_cm, qty_rolls, weight_kg_per_roll,
                        weight_total, weight_unit
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "qr_scan", tag["category"], tag["label"] or tag["roll_id"], tag["roll_id"],
                        tag["lot"], tag["order_no"],
                        tag["received_date"] or date.today().isoformat(),
                        tag["diameter_cm"], tag["width_cm"], qty, tag["weight_kg_per_roll"],
                        round(qty * tag["weight_kg_per_roll"], 2), tag["weight_unit"],
                    ),
                )

        qty_after = qty_before + qty if mtype == "IN" else qty_before - qty

        cur = conn.execute(
            """
            INSERT INTO stock_transactions
                (code, roll_id, lot, order_no, type, quantity, qty_before, qty_after, operator_name, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                normalized, tag["roll_id"], tag["lot"], tag["order_no"], mtype, qty,
                qty_before, qty_after, str(operator_name or "").strip(), str(note or "").strip(),
            ),
        )
        transaction_id = int(cur.lastrowid)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    result = lookup(normalized)
    result["transaction_id"] = transaction_id
    result["movement"] = {
        "type": mtype,
        "quantity": qty,
        "qty_before": qty_before,
        "qty_after": qty_after,
        "operator_name": str(operator_name or "").strip(),
    }
    return result


# =============================================================================
# HISTORY & DASHBOARD
# =============================================================================

def list_transactions(limit: int = 100, code: str = "") -> List[Dict]:
    init_qr_schema()
    normalized = normalize_code(code)
    with _connect() as conn:
        if normalized:
            rows = conn.execute(
                """
                SELECT st.*, COALESCE(t.label, st.roll_id) AS label
                FROM stock_transactions st
                LEFT JOIN qr_tags t ON t.code = st.code
                WHERE st.code = ?
                ORDER BY st.id DESC LIMIT ?
                """,
                (normalized, max(1, int(limit))),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT st.*, COALESCE(t.label, st.roll_id) AS label
                FROM stock_transactions st
                LEFT JOIN qr_tags t ON t.code = st.code
                ORDER BY st.id DESC LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
    return [dict(r) for r in rows]


DEMO_BATCHES = [
    # roll_id,   lot,    order,  label,                qty, kg,     diam,  width
    ("ROLL-001", "L001", "O100", "Kraft liner 100cm",   15, 1200.0, 100.0, 120.0),
    ("ROLL-002", "L002", "O100", "Kraft liner 110cm",   20,  950.0, 110.0, 110.0),
    ("ROLL-003", "L003", "O101", "Testliner 90cm",      12, 1500.0,  90.0, 130.0),
    ("ROLL-004", "L004", "O101", "Fluting 85cm",         8,  800.0,  85.0, 100.0),
    ("ROLL-005", "L005", "O102", "White top 95cm",      10, 1100.0,  95.0, 125.0),
    ("ROLL-006", "L006", "O102", "Kraft liner 105cm",    6, 1300.0, 105.0, 115.0),
    ("ROLL-007", "L007", "O103", "Testliner 92cm",      18, 1000.0,  92.0, 118.0),
    ("ROLL-008", "L008", "O103", "Fluting 108cm",        9, 1400.0, 108.0, 128.0),
    ("ROLL-009", "L009", "O104", "White top 88cm",      14,  975.0,  88.0, 112.0),
    ("ROLL-010", "L010", "O104", "Kraft liner 102cm",   11, 1250.0, 102.0, 122.0),
]


def seed_demo_inventory() -> Dict:
    """Populate an empty database with 10 demo batches and their QR tags.

    A serverless host gives each cold instance a blank /tmp, so without this the
    deployed demo would come up with nothing to scan. Never touches a database
    that already holds inventory.
    """
    from core.database import add_inventory_record

    init_qr_schema()
    with _connect() as conn:
        existing = conn.execute("SELECT COUNT(*) AS c FROM inventory_records").fetchone()["c"]
    if existing:
        return {"seeded": False, "reason": "inventory already present", "batches": 0}

    for roll_id, lot, order_no, label, qty, kg, diam, width in DEMO_BATCHES:
        add_inventory_record({
            "source_file": "demo_seed", "roll_id": roll_id, "product_text": label,
            "lot": lot, "order_no": order_no, "received_date": "2026-07-20",
            "diameter_cm": diam, "width_cm": width, "qty_rolls": qty,
            "weight_kg_per_roll": kg, "weight_unit": "kg",
        })

    result = sync_tags_from_inventory()
    return {"seeded": True, "batches": len(DEMO_BATCHES), "tags": result["total_tags"]}


def metrics() -> Dict:
    """Dashboard indicators computed straight from the database."""
    init_qr_schema()
    with _connect() as conn:
        totals = conn.execute(
            """
            SELECT COUNT(*) AS tagged_products,
                   COALESCE(SUM(stock), 0) AS total_units,
                   COALESCE(SUM(CASE WHEN stock = 0 THEN 1 ELSE 0 END), 0) AS out_of_stock,
                   COALESCE(SUM(stock * weight_kg_per_roll), 0) AS total_weight_kg
            FROM (
                SELECT t.code, t.weight_kg_per_roll,
                       COALESCE((
                           SELECT SUM(ir.qty_rolls) FROM inventory_records ir
                           WHERE ir.roll_id = t.roll_id
                             AND COALESCE(ir.lot, '') = t.lot
                             AND COALESCE(ir.order_no, '') = t.order_no
                       ), 0) AS stock
                FROM qr_tags t
            )
            """
        ).fetchone()

        today = conn.execute(
            """
            SELECT COUNT(*) AS c,
                   COALESCE(SUM(CASE WHEN type = 'IN'  THEN quantity ELSE 0 END), 0) AS units_in,
                   COALESCE(SUM(CASE WHEN type = 'OUT' THEN quantity ELSE 0 END), 0) AS units_out
            FROM stock_transactions
            -- created_at is stored in UTC; compare it on the operator's calendar day
            WHERE date(created_at, 'localtime') = date('now', 'localtime')
            """
        ).fetchone()

        all_time = conn.execute("SELECT COUNT(*) AS c FROM stock_transactions").fetchone()
        last = conn.execute(
            "SELECT created_at FROM stock_transactions ORDER BY id DESC LIMIT 1"
        ).fetchone()
        untagged = conn.execute(
            """
            SELECT COUNT(*) AS c FROM (
                SELECT ir.roll_id, COALESCE(ir.lot,'') AS lot, COALESCE(ir.order_no,'') AS order_no
                FROM inventory_records ir
                GROUP BY ir.roll_id, COALESCE(ir.lot,''), COALESCE(ir.order_no,'')
            ) g
            WHERE NOT EXISTS (
                SELECT 1 FROM qr_tags t
                WHERE t.roll_id = g.roll_id AND t.lot = g.lot AND t.order_no = g.order_no
            )
            """
        ).fetchone()

    return {
        "tagged_products": int(totals["tagged_products"] or 0),
        "total_units": int(totals["total_units"] or 0),
        "out_of_stock": int(totals["out_of_stock"] or 0),
        "total_weight_kg": round(float(totals["total_weight_kg"] or 0.0), 2),
        "transactions_today": int(today["c"] or 0),
        "units_in_today": int(today["units_in"] or 0),
        "units_out_today": int(today["units_out"] or 0),
        "transactions_total": int(all_time["c"] or 0),
        "last_movement_at": last["created_at"] if last else None,
        "untagged_groups": int(untagged["c"] or 0),
    }
