from datetime import date

from core.equipment import CONTAINER_40FT
from core.models import RollItem
from core.optimizer import OptimizerConfig, plan_load
from core.output_format import format_loading_sheet


def _roll(
    roll_id: str,
    diameter_cm: float,
    width_cm: float,
    weight_kg: int,
    received_date: date,
    qty: int = 1,
    stackable: bool = False,
    max_stack: int = 1,
) -> RollItem:
    return RollItem(
        roll_id=roll_id,
        diameter_cm=diameter_cm,
        width_cm=width_cm,
        weight_kg=weight_kg,
        received_date=received_date,
        qty=qty,
        stackable=stackable,
        max_stack=max_stack,
    )


def test_plan_load_payload_never_exceeded():
    inventory = [
        _roll("A", 100, 100, 12000, date(2025, 1, 1), qty=2),
        _roll("B", 100, 100, 8000, date(2025, 1, 2), qty=2),
    ]

    plan = plan_load(CONTAINER_40FT, inventory)

    assert plan.total_weight_kg <= CONTAINER_40FT.max_payload_kg


def test_plan_load_prefers_fifo_when_constraints_equal():
    inventory = [
        _roll("OLD", 90, 90, 3000, date(2024, 1, 1), qty=1),
        _roll("NEW", 90, 90, 3000, date(2025, 1, 1), qty=1),
    ]

    plan = plan_load(CONTAINER_40FT, inventory, OptimizerConfig(max_rows=1, prefer_fifo=True, enable_stacking=False))
    loaded_ids = [p.roll_id for p in plan.placed]

    assert loaded_ids
    assert loaded_ids[0].startswith("OLD")


def test_plan_load_allows_stacking_until_height_limit():
    inventory = [
        _roll("S", 40, 40, 1200, date(2024, 1, 1), qty=10, stackable=True, max_stack=10),
    ]

    plan = plan_load(CONTAINER_40FT, inventory, OptimizerConfig(max_rows=1, enable_stacking=True, max_stack=3))
    max_level = max((p.level for p in plan.placed), default=0)

    assert max_level == 3


def test_loading_sheet_contains_required_sections():
    inventory = [_roll("R1", 90, 90, 2000, date(2024, 1, 1), qty=1)]
    plan = plan_load(CONTAINER_40FT, inventory)
    sheet = format_loading_sheet(plan)

    assert "=== LOADING PLAN ===" in sheet
    assert "Space Utilization:" in sheet
    assert "=== PLACEMENT MAP" in sheet
    assert "=== PRODUCTS / ROLLS USED ===" in sheet


def test_loading_sheet_omits_remaining_inventory_summary():
    inventory = [
        _roll("USED", 90, 90, 2000, date(2024, 1, 1), qty=1),
        _roll("LEFTOVER", 90, 90, 2000, date(2024, 1, 2), qty=5),
    ]
    plan = plan_load(CONTAINER_40FT, inventory, OptimizerConfig(max_rows=1, enable_stacking=False))
    sheet = format_loading_sheet(plan)

    assert "=== REMAINING INVENTORY SUMMARY ===" not in sheet
    assert "LEFTOVER: 5 roll(s)" not in sheet
