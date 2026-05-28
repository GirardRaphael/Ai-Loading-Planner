from core.database import dedupe_inventory_records


def test_dedupe_inventory_records_merges_exact_duplicate_batches():
    records = [
        {
            "roll_id": "A",
            "lot": "L1",
            "order": "O1",
            "received_date": "2026-01-01",
            "diameter_cm": 100,
            "width_cm": 120,
            "qty_rolls": 2,
            "weight_kg_per_roll": 1000,
            "weight_total": 2000,
            "weight_unit": "kg",
        },
        {
            "roll_id": "A",
            "lot": "L1",
            "order": "O1",
            "received_date": "2026-01-01",
            "diameter_cm": 100,
            "width_cm": 120,
            "qty_rolls": 3,
            "weight_kg_per_roll": 1000,
            "weight_total": 3000,
            "weight_unit": "kg",
        },
    ]

    deduped = dedupe_inventory_records(records)

    assert len(deduped) == 1
    assert deduped[0]["qty_rolls"] == 5
    assert deduped[0]["weight_total"] == 5000


def test_dedupe_inventory_records_keeps_different_lots_separate():
    records = [
        {
            "roll_id": "A",
            "lot": "L1",
            "order": "O1",
            "received_date": "2026-01-01",
            "diameter_cm": 100,
            "width_cm": 120,
            "qty_rolls": 2,
            "weight_kg_per_roll": 1000,
            "weight_total": 2000,
            "weight_unit": "kg",
        },
        {
            "roll_id": "A",
            "lot": "L2",
            "order": "O1",
            "received_date": "2026-01-01",
            "diameter_cm": 100,
            "width_cm": 120,
            "qty_rolls": 2,
            "weight_kg_per_roll": 1000,
            "weight_total": 2000,
            "weight_unit": "kg",
        },
    ]

    assert len(dedupe_inventory_records(records)) == 2
