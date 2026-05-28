from __future__ import annotations
from dataclasses import dataclass
from typing import List, Tuple
from .models import EquipmentProfile, PlacedRoll

@dataclass(frozen=True)
class RuleConfig:
    max_front_ratio: float = 0.60   # front weight <= 60% of total
    max_back_ratio: float = 0.60    # back weight <= 60% of total
    # Simple balance rule: split rows into front half vs back half.
    # You can replace with axle math later.

def check_payload(equipment: EquipmentProfile, total_weight_kg: int) -> Tuple[bool, str]:
    if total_weight_kg <= equipment.max_payload_kg:
        return True, "PASS: Payload within limit."
    return False, f"FAIL: Payload {total_weight_kg}kg exceeds max {equipment.max_payload_kg}kg."

def check_stack_limits(placed: List[PlacedRoll], max_stack_by_roll_id: dict) -> Tuple[bool, str]:
    # Count max level by base roll id. Expanded IDs use "#<n>".
    max_level = {}
    for p in placed:
        base_id = p.roll_id.rsplit("#", 1)[0] if "#" in p.roll_id else p.roll_id
        max_level[base_id] = max(max_level.get(base_id, 0), p.level)
    for rid, lvl in max_level.items():
        allowed = max_stack_by_roll_id.get(rid, 1)
        if lvl > allowed:
            return False, f"FAIL: Roll {rid} stacked to level {lvl} (max {allowed})."
    return True, "PASS: Stack limits respected."

def check_weight_balance(placed: List[PlacedRoll], rule_cfg: RuleConfig) -> Tuple[bool, str]:
    if not placed:
        return True, "PASS: No cargo."
    max_row = max(p.row for p in placed)
    split = max(1, max_row // 2)

    front = sum(p.weight_kg for p in placed if p.row <= split)
    back  = sum(p.weight_kg for p in placed if p.row > split)
    total = front + back
    if total == 0:
        return True, "PASS: No weight."

    front_ratio = front / total
    back_ratio = back / total

    if front_ratio > rule_cfg.max_front_ratio:
        return False, f"FAIL: Front weight ratio {front_ratio:.2f} > {rule_cfg.max_front_ratio:.2f}"
    if back_ratio > rule_cfg.max_back_ratio:
        return False, f"FAIL: Back weight ratio {back_ratio:.2f} > {rule_cfg.max_back_ratio:.2f}"

    return True, f"PASS: Weight balance OK (front {front_ratio:.2f}, back {back_ratio:.2f})."
