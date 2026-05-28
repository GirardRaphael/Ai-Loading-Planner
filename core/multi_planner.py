from __future__ import annotations
from dataclasses import dataclass
from typing import List, Dict, Optional, Tuple

from .models import RollItem, LoadingPlan, PlacedRoll
from .optimizer import plan_load, OptimizerConfig


def _collapse_placed_to_base_ids(placed: List[PlacedRoll]) -> List[str]:
    """
    Optimizer expands roll_id like 'SCF0002-LOT1#1'.
    We map consumption back to the base id (before '#<n>').
    This avoids conflicts with real IDs that may contain '-123'.
    """
    base_ids = []
    for p in placed:
        rid = p.roll_id
        parts = rid.rsplit("#", 1)
        if len(parts) == 2 and parts[1].isdigit():
            base_ids.append(parts[0])
        else:
            base_ids.append(rid)
    return base_ids



def _decrement_inventory(inventory: List[RollItem], consumed_base_ids: List[str]) -> List[RollItem]:
    """
    Decrease qty in inventory for each consumed base id.
    Returns a NEW list (does not mutate original list).
    """
    # Count consumed per base id
    consumed_count: Dict[str, int] = {}
    for bid in consumed_base_ids:
        consumed_count[bid] = consumed_count.get(bid, 0) + 1

    updated: List[RollItem] = []
    for it in inventory:
        used = consumed_count.get(it.roll_id, 0)
        remaining_qty = it.qty - used
        if remaining_qty > 0:
            updated.append(RollItem(
                roll_id=it.roll_id,
                diameter_cm=it.diameter_cm,
                width_cm=it.width_cm,
                weight_kg=it.weight_kg,
                received_date=it.received_date,
                qty=remaining_qty,
                stackable=it.stackable,
                max_stack=it.max_stack,
                handling_notes=it.handling_notes
            ))
        # if remaining_qty <= 0, fully consumed: drop it

    return updated


def _apply_priority(
    inventory: List[RollItem],
    container_num: int,
    constraints: List[Dict],
) -> List[RollItem]:
    """Move priority products for this container to the front of the inventory list."""
    my = [c for c in constraints if int(c.get("container", 0)) == container_num]
    if not my:
        return inventory

    priority_bases: set[str] = set()
    for c in my:
        prod = str(c.get("product", "")).strip()
        if prod:
            priority_bases.add(prod.split("|")[0].strip())
            priority_bases.add(prod)

    def is_priority(item: RollItem) -> bool:
        base = str(item.roll_id).split("|")[0].strip()
        return base in priority_bases or str(item.roll_id) in priority_bases

    return [it for it in inventory if is_priority(it)] + [it for it in inventory if not is_priority(it)]


@dataclass
class MultiPlanResult:
    plans: List[LoadingPlan]
    remaining_inventory: List[RollItem]


def plan_multiple(
    equipment,
    inventory: List[RollItem],
    count: int,
    optimizer_cfg: OptimizerConfig = OptimizerConfig(),
    priority_constraints: Optional[List[Dict]] = None,
) -> MultiPlanResult:
    """
    Generate `count` loading plans sequentially.
    After each plan, remove the used rolls from inventory (qty decreases).
    Stops early if no more rolls can be loaded.
    """
    plans: List[LoadingPlan] = []
    current_inventory = list(inventory)
    _constraints = priority_constraints or []

    for i in range(count):
        container_num = i + 1
        working_inventory = _apply_priority(current_inventory, container_num, _constraints)
        plan = plan_load(equipment, working_inventory, optimizer_cfg)

        # If nothing loaded, stop early
        if not plan.placed:
            break

        plans.append(plan)

        consumed_base_ids = _collapse_placed_to_base_ids(plan.placed)
        current_inventory = _decrement_inventory(current_inventory, consumed_base_ids)

        # If inventory empty, stop
        if not current_inventory:
            break

    return MultiPlanResult(plans=plans, remaining_inventory=current_inventory)
