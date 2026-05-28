from datetime import date

from core.agents import LoadingPlannerOrchestrator, required_products_for_plan
from core.equipment import CONTAINER_40FT
from core.models import RollItem


def test_agent_orchestrator_generates_valid_plan():
    inventory = [
        RollItem("A", 100, 100, 1200, date(2025, 1, 1), qty=10, stackable=True, max_stack=2),
        RollItem("B", 90, 90, 800, date(2025, 1, 2), qty=10, stackable=False, max_stack=1),
    ]

    result = LoadingPlannerOrchestrator().generate(CONTAINER_40FT, inventory, count=1)

    assert result.plans
    assert result.passed
    assert any("InventoryAgent" in line for line in result.agent_log)
    assert any("ValidationAgent" in line for line in result.agent_log)


def test_required_products_collapses_expanded_roll_ids():
    inventory = [
        RollItem("A", 100, 100, 1200, date(2025, 1, 1), qty=3, stackable=False, max_stack=1),
    ]
    result = LoadingPlannerOrchestrator().generate(CONTAINER_40FT, inventory, count=1)

    required = required_products_for_plan(result.plans[0])

    assert required == [{"product": "A", "qty_required": 3}]
