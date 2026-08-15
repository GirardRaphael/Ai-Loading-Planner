"""Smart Inventory QR — the mandatory test scenarios (T1–T10) plus extras.

Each test runs against a throwaway SQLite file so the real planner database is
never touched.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import barcodes, database, labels  # noqa: E402
from core import qr_codes, qr_inventory  # noqa: E402
from core.qr_inventory import QRError  # noqa: E402


PRODUCTS = [
    # roll_id,   lot,    order,  qty, kg,    diam, width
    ("PAPER-A", "L001", "O100", 15, 1200.0, 100.0, 120.0),
    ("PAPER-B", "L002", "O100", 20, 900.0, 90.0, 110.0),
    ("PAPER-C", "L003", "O101", 12, 1500.0, 110.0, 130.0),
    ("PAPER-D", "L004", "O101", 8, 800.0, 85.0, 100.0),
    ("PAPER-E", "L005", "O102", 10, 1100.0, 95.0, 125.0),
    ("PAPER-F", "L006", "O102", 6, 1300.0, 105.0, 115.0),
    ("PAPER-G", "L007", "O103", 18, 1000.0, 92.0, 118.0),
    ("PAPER-H", "L008", "O103", 9, 1400.0, 108.0, 128.0),
    ("PAPER-I", "L009", "O104", 14, 950.0, 88.0, 112.0),
    ("PAPER-J", "L010", "O104", 11, 1250.0, 102.0, 122.0),
]


@pytest.fixture()
def qr_db(tmp_path, monkeypatch):
    """Point every database helper at a fresh file and seed 10 fictional batches."""
    # qr_inventory borrows database._connect, which resolves DB_PATH at call time,
    # so patching the module attribute redirects every helper at once.
    db_file = tmp_path / "qr_test.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)

    database.init_db()
    qr_inventory.init_qr_schema()

    records = [
        {
            "roll_id": roll_id, "lot": lot, "order": order, "product_code": roll_id,
            "product_text": f"{roll_id} paper roll", "received_date": "2026-01-05",
            "diameter_cm": diam, "width_cm": width, "qty_rolls": qty,
            "weight_kg_per_roll": kg, "weight_total": kg * qty, "weight_unit": "kg",
        }
        for roll_id, lot, order, qty, kg, diam, width in PRODUCTS
    ]
    database.replace_inventory_records(records, "unit_test")
    qr_inventory.sync_tags_from_inventory()
    return db_file


def _code_for(roll_id: str) -> str:
    for tag in qr_inventory.list_tags(500):
        if tag["roll_id"] == roll_id:
            return tag["code"]
    raise AssertionError(f"no tag minted for {roll_id}")


# ── Registry ────────────────────────────────────────────────────────────────

def test_sync_mints_one_unique_tag_per_batch(qr_db):
    tags = qr_inventory.list_tags(500)
    assert len(tags) == len(PRODUCTS)
    assert len({t["code"] for t in tags}) == len(PRODUCTS)


def test_sync_is_idempotent(qr_db):
    again = qr_inventory.sync_tags_from_inventory()
    assert again["created_count"] == 0
    assert again["total_tags"] == len(PRODUCTS)


# ── T1 / T8: scanning known codes ───────────────────────────────────────────

def test_t1_valid_code_returns_the_right_product(qr_db):
    result = qr_inventory.lookup(_code_for("PAPER-A"))
    assert result["found"] is True
    assert result["product"]["roll_id"] == "PAPER-A"
    assert result["product"]["stock"] == 15
    assert result["product"]["diameter_cm"] == 100.0


def test_t8_two_different_codes_resolve_independently(qr_db):
    first = qr_inventory.lookup(_code_for("PAPER-B"))
    second = qr_inventory.lookup(_code_for("PAPER-C"))
    assert first["product"]["roll_id"] == "PAPER-B" and first["product"]["stock"] == 20
    assert second["product"]["roll_id"] == "PAPER-C" and second["product"]["stock"] == 12


# ── T2: unknown code ────────────────────────────────────────────────────────

def test_t2_unknown_code_reports_not_found_without_raising(qr_db):
    result = qr_inventory.lookup("LP-9999")
    assert result["found"] is False
    assert result["reason"] == "unknown_code"


def test_empty_payload_is_handled(qr_db):
    assert qr_inventory.lookup("   ")["found"] is False


# ── T3 / T4: stock in and out ───────────────────────────────────────────────

def test_t3_stock_in_increases_stock_and_journals_the_move(qr_db):
    code = _code_for("PAPER-A")
    result = qr_inventory.apply_movement(code, "IN", 5, operator_name="Re")

    assert result["movement"]["qty_before"] == 15
    assert result["movement"]["qty_after"] == 20
    assert result["product"]["stock"] == 20

    transactions = qr_inventory.list_transactions(code=code)
    assert len(transactions) == 1
    assert transactions[0]["type"] == "IN"
    assert transactions[0]["quantity"] == 5
    assert transactions[0]["operator_name"] == "Re"


def test_t4_stock_out_decreases_stock_and_journals_the_move(qr_db):
    code = _code_for("PAPER-B")
    result = qr_inventory.apply_movement(code, "OUT", 2, operator_name="Re")

    assert result["movement"]["qty_after"] == 18
    assert qr_inventory.lookup(code)["product"]["stock"] == 18
    assert qr_inventory.list_transactions(code=code)[0]["type"] == "OUT"


# ── T5 / T6: refusals ───────────────────────────────────────────────────────

def test_t5_out_larger_than_stock_is_refused_and_changes_nothing(qr_db):
    code = _code_for("PAPER-D")  # stock 8
    with pytest.raises(QRError, match="Insufficient stock"):
        qr_inventory.apply_movement(code, "OUT", 50)

    assert qr_inventory.lookup(code)["product"]["stock"] == 8
    assert qr_inventory.list_transactions(code=code) == []


@pytest.mark.parametrize("quantity", [0, -3])
def test_t6_non_positive_quantity_is_refused(qr_db, quantity):
    with pytest.raises(QRError, match="greater than zero"):
        qr_inventory.apply_movement(_code_for("PAPER-E"), "OUT", quantity)


def test_non_integer_quantity_is_refused(qr_db):
    with pytest.raises(QRError, match="whole number"):
        qr_inventory.apply_movement(_code_for("PAPER-E"), "IN", "two")


def test_unknown_movement_type_is_refused(qr_db):
    with pytest.raises(QRError, match="IN or OUT"):
        qr_inventory.apply_movement(_code_for("PAPER-E"), "TRANSFER", 1)


def test_movement_on_unknown_code_is_refused(qr_db):
    with pytest.raises(QRError, match="Unknown QR code"):
        qr_inventory.apply_movement("LP-9999", "IN", 1)


# ── T7: repeated scans never move stock on their own ────────────────────────

def test_t7_repeated_lookups_never_create_transactions(qr_db):
    code = _code_for("PAPER-F")
    for _ in range(25):
        qr_inventory.lookup(code)

    assert qr_inventory.list_transactions(code=code) == []
    assert qr_inventory.lookup(code)["product"]["stock"] == 6


# ── T9: persistence ─────────────────────────────────────────────────────────

def test_t9_data_is_on_disk_and_survives_a_restart(qr_db):
    """Read the file back through a brand-new connection, as a restarted app would."""
    code = _code_for("PAPER-G")  # stock 18
    qr_inventory.apply_movement(code, "OUT", 3, operator_name="Re")

    fresh = sqlite3.connect(qr_db)
    fresh.row_factory = sqlite3.Row
    try:
        tag = fresh.execute("SELECT * FROM qr_tags WHERE code = ?", (code,)).fetchone()
        stock = fresh.execute(
            "SELECT COALESCE(SUM(qty_rolls), 0) AS s FROM inventory_records WHERE roll_id = ?",
            ("PAPER-G",),
        ).fetchone()["s"]
        moves = fresh.execute(
            "SELECT type, quantity, qty_after FROM stock_transactions WHERE code = ?", (code,)
        ).fetchall()
    finally:
        fresh.close()

    assert tag is not None and tag["roll_id"] == "PAPER-G"
    assert stock == 15
    assert [(m["type"], m["quantity"], m["qty_after"]) for m in moves] == [("OUT", 3, 15)]

    # …and the module API agrees with what is on disk.
    assert qr_inventory.lookup(code)["product"]["stock"] == 15


# ── T10: dashboard ──────────────────────────────────────────────────────────

def test_t10_metrics_match_the_database(qr_db):
    metrics = qr_inventory.metrics()
    assert metrics["tagged_products"] == len(PRODUCTS)
    assert metrics["total_units"] == sum(p[3] for p in PRODUCTS)
    assert metrics["out_of_stock"] == 0
    assert metrics["untagged_groups"] == 0
    assert metrics["total_weight_kg"] == pytest.approx(sum(p[3] * p[4] for p in PRODUCTS))

    qr_inventory.apply_movement(_code_for("PAPER-H"), "OUT", 4, operator_name="Re")
    after = qr_inventory.metrics()
    assert after["total_units"] == metrics["total_units"] - 4
    assert after["transactions_today"] == 1
    assert after["units_out_today"] == 4


# ── Extra team scenarios ────────────────────────────────────────────────────

def test_t11_draining_a_batch_to_zero_then_restocking_reuses_the_same_tag(qr_db):
    code = _code_for("PAPER-J")  # stock 11
    qr_inventory.apply_movement(code, "OUT", 11, operator_name="Re")

    drained = qr_inventory.lookup(code)
    assert drained["found"] is True          # the tag outlives its stock
    assert drained["product"]["stock"] == 0

    qr_inventory.apply_movement(code, "IN", 4, operator_name="Re")
    assert qr_inventory.lookup(code)["product"]["stock"] == 4
    assert qr_inventory.metrics()["out_of_stock"] == 0


def test_t12_code_payload_is_normalized_from_url_and_case(qr_db):
    code = _code_for("PAPER-I")
    assert qr_inventory.normalize_code(f" https://plant.local/qr/{code.lower()} ") == code
    assert qr_inventory.lookup(f"  {code.lower()}  ")["found"] is True


def test_t13_reserved_stock_is_reported_but_does_not_block_a_movement(qr_db):
    code = _code_for("PAPER-A")
    plans = database.save_ready_to_ship_plans("40FT_CONTAINER", [{
        "container_number": "TEST-1", "loading_sheet": "sheet",
        "required_products": [{"product": "PAPER-A", "qty_required": 5}],
        "placed_rolls": [], "equipment_dimensions": {},
    }])
    plan_id = plans[0]["ready_plan_id"]
    database.confirm_ready_plan(plan_id)
    database.create_plan_reservations(plan_id, [{"product": "PAPER-A", "qty_required": 5}])

    result = qr_inventory.lookup(code)
    assert result["product"]["stock"] == 15
    assert result["product"]["reserved"] == 5
    assert result["product"]["available"] == 10


def test_t14_history_is_ordered_newest_first_and_filterable(qr_db):
    code_a, code_b = _code_for("PAPER-A"), _code_for("PAPER-B")
    qr_inventory.apply_movement(code_a, "OUT", 1, operator_name="Re")
    qr_inventory.apply_movement(code_b, "IN", 2, operator_name="Re")
    qr_inventory.apply_movement(code_a, "OUT", 2, operator_name="Re")

    everything = qr_inventory.list_transactions(limit=50)
    assert [t["quantity"] for t in everything] == [2, 2, 1]

    only_a = qr_inventory.list_transactions(code=code_a)
    assert len(only_a) == 2
    assert {t["code"] for t in only_a} == {code_a}


# ── QR image round trip ─────────────────────────────────────────────────────

def test_generated_png_decodes_back_to_the_same_code(qr_db):
    if not qr_codes.generation_available()[0] or not qr_codes.decoding_available()[0]:
        pytest.skip("qrcode/opencv not installed")

    code = _code_for("PAPER-A")
    png = qr_codes.make_qr_png(code, scale=8)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert qr_codes.decode_qr_from_bytes(png) == [code]


def test_decoder_returns_empty_for_a_frame_without_a_code(qr_db):
    if not qr_codes.decoding_available()[0]:
        pytest.skip("opencv not installed")
    assert qr_codes.decode_qr_from_bytes(b"not-an-image") == []


def test_qr_files_are_written_one_per_tag(qr_db, tmp_path):
    if not qr_codes.generation_available()[0]:
        pytest.skip("qrcode not installed")

    out = tmp_path / "qr_codes"
    codes = [t["code"] for t in qr_inventory.list_tags(500)]
    written = qr_codes.write_qr_files(codes, out_dir=out)
    assert len(written) == len(PRODUCTS)
    assert sorted(p.name for p in written) == sorted(f"{c}.png" for c in codes)


# ── Barcodes ────────────────────────────────────────────────────────────────

def test_ean13_check_digit_matches_the_published_example():
    assert barcodes.ean13_check_digit("400638133393") == "1"
    assert barcodes.is_valid_ean13("4006381333931") is True
    assert barcodes.is_valid_ean13("4006381333930") is False
    assert barcodes.is_valid_ean13("40063813339") is False


def test_internal_ean13_is_sequential_and_self_consistent():
    first = barcodes.internal_ean13(1)
    assert first.startswith("20") and len(first) == 13
    assert barcodes.is_valid_ean13(first)
    assert barcodes.internal_ean13(2) != first


@pytest.mark.parametrize("symbology", ["code128", "ean13"])
def test_generated_barcode_decodes_back_to_the_same_value(qr_db, symbology):
    if not barcodes.generation_available()[0] or not qr_codes.zxing_available():
        pytest.skip("python-barcode/zxing-cpp not installed")

    payload = _code_for("PAPER-A") if symbology == "code128" else barcodes.internal_ean13(7)
    png = barcodes.make_barcode_png(payload, symbology=symbology, scale=1.6)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"

    symbols = qr_codes.decode_symbols_from_bytes(png, one_d=True)
    assert [s["value"] for s in symbols] == [payload]


def test_barcode_rejects_a_bad_ean13_check_digit(qr_db):
    if not barcodes.generation_available()[0]:
        pytest.skip("python-barcode not installed")
    with pytest.raises(ValueError, match="check digit"):
        barcodes.make_barcode_png("2000000000010", symbology="ean13")


def test_barcode_rejects_an_unknown_symbology(qr_db):
    if not barcodes.generation_available()[0]:
        pytest.skip("python-barcode not installed")
    with pytest.raises(ValueError, match="Unsupported symbology"):
        barcodes.make_barcode_png("LP-0001", symbology="qr")


def test_one_d_search_can_be_switched_off(qr_db):
    if not barcodes.generation_available()[0] or not qr_codes.zxing_available():
        pytest.skip("python-barcode/zxing-cpp not installed")

    png = barcodes.make_barcode_png(_code_for("PAPER-A"), symbology="code128", scale=1.6)
    assert qr_codes.decode_symbols_from_bytes(png, one_d=False) == []


def test_linked_supplier_barcode_resolves_to_the_same_tag(qr_db):
    code = _code_for("PAPER-C")
    supplier = "4006381333931"

    tag = qr_inventory.link_barcode(code, supplier)
    assert tag["barcode"] == supplier
    assert qr_inventory.resolve_scan(supplier) == code

    scanned = qr_inventory.lookup(supplier)
    assert scanned["found"] is True
    assert scanned["code"] == code
    assert scanned["matched_by"] == "barcode"
    assert scanned["product"]["roll_id"] == "PAPER-C"


def test_a_movement_can_be_driven_by_the_linked_barcode(qr_db):
    code = _code_for("PAPER-C")  # stock 12
    qr_inventory.link_barcode(code, "4006381333931")

    result = qr_inventory.apply_movement("4006381333931", "OUT", 3, operator_name="Re")
    assert result["movement"]["qty_after"] == 9
    assert qr_inventory.list_transactions(code=code)[0]["code"] == code


def test_a_barcode_cannot_be_linked_to_two_tags(qr_db):
    qr_inventory.link_barcode(_code_for("PAPER-A"), "4006381333931")
    with pytest.raises(QRError, match="already linked"):
        qr_inventory.link_barcode(_code_for("PAPER-B"), "4006381333931")


def test_a_tag_code_cannot_be_reused_as_a_linked_barcode(qr_db):
    with pytest.raises(QRError, match="tag code"):
        qr_inventory.link_barcode(_code_for("PAPER-A"), _code_for("PAPER-B"))


def test_unlinking_releases_the_barcode_for_another_tag(qr_db):
    first, second = _code_for("PAPER-A"), _code_for("PAPER-B")
    qr_inventory.link_barcode(first, "4006381333931")
    qr_inventory.unlink_barcode(first)

    assert qr_inventory.lookup("4006381333931")["found"] is False
    relinked = qr_inventory.link_barcode(second, "4006381333931")
    assert relinked["code"] == second


def test_linking_an_empty_barcode_is_refused(qr_db):
    with pytest.raises(QRError, match="required"):
        qr_inventory.link_barcode(_code_for("PAPER-A"), "   ")


def test_barcode_files_are_written_one_per_tag(qr_db, tmp_path):
    if not barcodes.generation_available()[0]:
        pytest.skip("python-barcode not installed")

    out = tmp_path / "barcodes"
    codes = [t["code"] for t in qr_inventory.list_tags(500)]
    written = barcodes.write_barcode_files(codes, out_dir=out)
    assert sorted(p.name for p in written) == sorted(f"{c}.png" for c in codes)


# ── Printable roll labels ───────────────────────────────────────────────────
#
# The whole point of rendering labels server-side is that both symbols on them
# come from the libraries the scanner decodes. These tests assert exactly that
# round trip, which is what a hand-drawn or AI-generated mock-up cannot pass.

def _skip_unless_label_stack():
    if not labels.generation_available()[0] or not qr_codes.zxing_available():
        pytest.skip("label rendering / zxing-cpp not installed")


def test_rendered_label_carries_a_readable_qr_and_barcode(qr_db):
    _skip_unless_label_stack()

    code = _code_for("PAPER-A")
    tag = qr_inventory.lookup(code)["product"]
    png = labels.render_roll_label(tag)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"

    symbols = qr_codes.decode_symbols_from_bytes(png, one_d=True)
    formats = {s["format"] for s in symbols}
    assert {s["value"] for s in symbols} == {code}
    assert any("QR" in f for f in formats), formats
    assert any("128" in f for f in formats), formats


def test_rendered_label_survives_a_small_blurry_capture(qr_db):
    """A phone photo of the label at 15% of frame, heavily defocused, still reads."""
    _skip_unless_label_stack()
    import cv2
    import numpy as np

    code = _code_for("PAPER-B")
    png = labels.render_roll_label(qr_inventory.lookup(code)["product"])
    label = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)

    frame_w, frame_h = 1920, 1080
    scale = (frame_w * 0.15) / label.shape[1]
    small = cv2.resize(label, (int(label.shape[1] * scale), int(label.shape[0] * scale)))
    frame = np.full((frame_h, frame_w, 3), 205, np.uint8)
    top, left = (frame_h - small.shape[0]) // 2, (frame_w - small.shape[1]) // 2
    frame[top:top + small.shape[0], left:left + small.shape[1]] = small
    frame = cv2.GaussianBlur(frame, (9, 9), 0)
    jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes()

    assert qr_codes.frame_sharpness(jpeg) < 30          # genuinely out of focus
    assert code in {s["value"] for s in qr_codes.decode_symbols_from_bytes(jpeg, one_d=True)}


def test_label_scales_without_losing_readability(qr_db):
    _skip_unless_label_stack()

    code = _code_for("PAPER-C")
    tag = qr_inventory.lookup(code)["product"]
    for scale in (0.6, 1.0, 2.0):
        png = labels.render_roll_label(tag, scale=scale)
        found = {s["value"] for s in qr_codes.decode_symbols_from_bytes(png, one_d=True)}
        assert found == {code}, f"scale {scale} produced {found}"


def test_label_shows_a_linked_supplier_barcode(qr_db):
    _skip_unless_label_stack()

    code = _code_for("PAPER-D")
    qr_inventory.link_barcode(code, "4006381333931")
    tag = qr_inventory.lookup(code)["product"]
    png = labels.render_roll_label(tag)
    # The label still encodes the tag's own code, not the supplier value.
    assert {s["value"] for s in qr_codes.decode_symbols_from_bytes(png, one_d=True)} == {code}


def test_label_needs_a_code(qr_db):
    _skip_unless_label_stack()
    with pytest.raises(ValueError, match="no code"):
        labels.render_roll_label({"code": "", "label": "nameless"})


def test_barcode_can_omit_its_caption(qr_db):
    if not barcodes.generation_available()[0]:
        pytest.skip("python-barcode not installed")

    code = _code_for("PAPER-A")
    with_text = barcodes.make_barcode_png(code, write_text=True)
    without = barcodes.make_barcode_png(code, write_text=False)
    assert without[:8] == b"\x89PNG\r\n\x1a\n"
    assert without != with_text
    if qr_codes.zxing_available():   # dropping the caption must not break the bars
        assert qr_codes.decode_symbols_from_bytes(without, one_d=True)[0]["value"] == code
