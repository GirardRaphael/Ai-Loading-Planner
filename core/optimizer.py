from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Dict, Iterable, List, Optional, Tuple

from .models import EquipmentProfile, LoadingPlan, PlacedRoll, RollItem


@dataclass(frozen=True)
class OptimizerConfig:
    """
    Conservative, deterministic planning options.

    The solver optimizes loaded roll volume first, then payload use, then FIFO.
    It is a heuristic planner designed for repeatable operating plans, not a
    legal compliance engine. Company securement/AAR rules must still be supplied
    as explicit constraints before the app can claim compliance.
    """

    max_rows: Optional[int] = None
    prefer_fifo: bool = True
    enable_stacking: bool = True
    max_lanes_per_row: int = 6
    max_stack: int = 3
    max_fifo_lookahead: int = 250
    front_back_tolerance_pct: float = 18.0
    min_payload_stop_kg: int = 50


def _base_roll_id(expanded_roll_id: str) -> str:
    parts = str(expanded_roll_id).rsplit("#", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return parts[0]
    return str(expanded_roll_id)


def expand_inventory(inventory: List[RollItem]) -> List[RollItem]:
    expanded: List[RollItem] = []
    for item in inventory:
        for i in range(max(0, int(item.qty))):
            expanded.append(
                RollItem(
                    roll_id=f"{item.roll_id}#{i + 1}" if item.qty > 1 else item.roll_id,
                    diameter_cm=float(item.diameter_cm),
                    width_cm=float(item.width_cm),
                    weight_kg=int(round(item.weight_kg)),
                    received_date=item.received_date,
                    qty=1,
                    stackable=bool(item.stackable),
                    max_stack=max(1, int(item.max_stack)),
                    handling_notes=item.handling_notes,
                )
            )
    return expanded


def roll_volume_m3(item: RollItem | PlacedRoll) -> float:
    diameter_m = max(0.0, float(item.diameter_cm) / 100.0)
    height_m = max(0.0, float(item.width_cm) / 100.0)
    radius_m = diameter_m / 2.0
    return math.pi * radius_m * radius_m * height_m


def _footprint_area_m2(item: RollItem | PlacedRoll) -> float:
    diameter_m = max(0.0, float(item.diameter_cm) / 100.0)
    return diameter_m * diameter_m


def _sort_fifo(items: Iterable[RollItem]) -> List[RollItem]:
    return sorted(items, key=lambda x: (x.received_date, x.roll_id))


def _is_dimensionally_valid(equipment: EquipmentProfile, item: RollItem) -> Tuple[bool, str]:
    diameter_m = item.diameter_cm / 100.0
    height_m = item.width_cm / 100.0
    if item.diameter_cm <= 0 or item.width_cm <= 0 or item.weight_kg <= 0:
        return False, "invalid dimension or weight"
    if diameter_m > equipment.internal_width_m:
        return False, "diameter exceeds equipment width"
    if diameter_m > equipment.internal_length_m:
        return False, "diameter exceeds equipment length"
    if height_m > equipment.internal_height_m:
        return False, "standing height exceeds equipment height"
    if diameter_m > equipment.door_width_m or height_m > equipment.door_height_m:
        return False, "roll does not fit through door opening"
    return True, ""


def _lane_name(index: int, total_lanes: int) -> str:
    if total_lanes == 1:
        return "C"
    if total_lanes == 2:
        return ["L", "R"][index]
    if total_lanes == 3:
        return ["L", "C", "R"][index]
    return f"L{index + 1}"


def _select_candidate(
    candidates: List[RollItem],
    remaining_payload_kg: int,
    max_diameter_m: float,
    equipment: EquipmentProfile,
    cfg: OptimizerConfig,
    fifo_floor: Optional[date],
) -> Optional[RollItem]:
    feasible: List[RollItem] = []
    for item in candidates[: max(1, cfg.max_fifo_lookahead)]:
        diameter_m = item.diameter_cm / 100.0
        height_m = item.width_cm / 100.0
        if item.weight_kg > remaining_payload_kg:
            continue
        if diameter_m > max_diameter_m:
            continue
        if height_m > equipment.internal_height_m:
            continue
        feasible.append(item)

    if not feasible:
        return None

    oldest = min(i.received_date for i in feasible)

    def score(item: RollItem) -> Tuple[float, float, float, float, int, str]:
        volume = roll_volume_m3(item)
        footprint = _footprint_area_m2(item)
        density_value = volume / max(1.0, item.weight_kg)
        fifo_penalty_days = max(0, (item.received_date - oldest).days)
        if fifo_floor is not None:
            fifo_penalty_days += max(0, (item.received_date - fifo_floor).days)
        # Space comes first. Density helps choose lighter rolls when that fills
        # more space under a tight payload. FIFO is a tie-break, not a hard lock.
        return (
            round(volume, 6),
            round(footprint, 6),
            round(density_value, 9),
            -float(fifo_penalty_days),
            -item.weight_kg,
            item.roll_id,
        )

    return max(feasible, key=score)


def _remove_item(items: List[RollItem], item: RollItem) -> None:
    for idx, candidate in enumerate(items):
        if candidate.roll_id == item.roll_id:
            del items[idx]
            return


def _stack_limit(equipment: EquipmentProfile, item: RollItem, cfg: OptimizerConfig) -> int:
    if not cfg.enable_stacking or not item.stackable:
        return 1
    physical_limit = max(1, int(equipment.internal_height_m // max(0.01, item.width_cm / 100.0)))
    return max(1, min(int(item.max_stack), int(cfg.max_stack), physical_limit))


def _build_weight_balance(equipment: EquipmentProfile, placed: List[PlacedRoll]) -> Dict[str, float]:
    if not placed:
        return {
            "front_kg": 0.0,
            "back_kg": 0.0,
            "front_pct": 0.0,
            "back_pct": 0.0,
            "front_back_delta_pct": 0.0,
        }
    midpoint = equipment.internal_length_m / 2.0
    front = sum(p.weight_kg for p in placed if p.x_m < midpoint)
    back = sum(p.weight_kg for p in placed if p.x_m >= midpoint)
    total = front + back
    front_pct = (front / total * 100.0) if total else 0.0
    back_pct = (back / total * 100.0) if total else 0.0
    return {
        "front_kg": round(front, 2),
        "back_kg": round(back, 2),
        "front_pct": round(front_pct, 2),
        "back_pct": round(back_pct, 2),
        "front_back_delta_pct": round(abs(front_pct - back_pct), 2),
    }


def _space_utilization_pct(equipment: EquipmentProfile, placed: List[PlacedRoll]) -> float:
    capacity = equipment.internal_length_m * equipment.internal_width_m * equipment.internal_height_m
    if capacity <= 0:
        return 0.0
    used = sum(roll_volume_m3(p) for p in placed)
    return round(used / capacity * 100.0, 2)


def _floor_utilization_pct(equipment: EquipmentProfile, placed: List[PlacedRoll]) -> float:
    capacity = equipment.internal_length_m * equipment.internal_width_m
    if capacity <= 0:
        return 0.0
    floor_rolls: Dict[Tuple[int, str], PlacedRoll] = {}
    for p in placed:
        if p.level == 1:
            floor_rolls[(p.row, p.lane)] = p
    used = sum(_footprint_area_m2(p) for p in floor_rolls.values())
    return round(used / capacity * 100.0, 2)


def _remaining_inventory(expanded_items: List[RollItem], placed: List[PlacedRoll]) -> Dict[str, int]:
    placed_ids = {p.roll_id for p in placed}
    remaining: Dict[str, int] = {}
    for item in expanded_items:
        if item.roll_id not in placed_ids:
            base_id = _base_roll_id(item.roll_id)
            remaining[base_id] = remaining.get(base_id, 0) + 1
    return remaining


def _validation_notes(
    equipment: EquipmentProfile,
    placed: List[PlacedRoll],
    total_weight: int,
    cfg: OptimizerConfig,
) -> List[str]:
    checks: List[str] = []
    if total_weight <= equipment.max_payload_kg:
        checks.append(f"PASS payload: {total_weight} kg <= {equipment.max_payload_kg} kg.")
    else:
        checks.append(f"FAIL payload: {total_weight} kg > {equipment.max_payload_kg} kg.")

    out_of_bounds = [
        p.roll_id
        for p in placed
        if p.x_m + p.footprint_length_m > equipment.internal_length_m + 1e-6
        or p.y_m + p.footprint_width_m > equipment.internal_width_m + 1e-6
        or p.height_m * p.level > equipment.internal_height_m + 1e-6
    ]
    if out_of_bounds:
        checks.append(f"FAIL dimensions: {len(out_of_bounds)} placed roll(s) exceed equipment envelope.")
    else:
        checks.append("PASS dimensions: all placed rolls fit inside the equipment envelope.")

    balance = _build_weight_balance(equipment, placed)
    if balance["front_back_delta_pct"] <= cfg.front_back_tolerance_pct:
        checks.append(
            "PASS balance: front/back delta "
            f"{balance['front_back_delta_pct']}% <= {cfg.front_back_tolerance_pct}%."
        )
    else:
        checks.append(
            "WARN balance: front/back delta "
            f"{balance['front_back_delta_pct']}% > {cfg.front_back_tolerance_pct}%."
        )

    checks.append(
        "NOTICE compliance: plan checks the configured constraints only; company SOP/AAR rules must be reviewed separately."
    )
    return checks


def _rebalance_rows_longitudinal(equipment: EquipmentProfile, placed: List[PlacedRoll]) -> bool:
    if not placed:
        return False

    groups: Dict[int, List[PlacedRoll]] = {}
    for p in placed:
        groups.setdefault(p.row, []).append(p)

    row_data = []
    for original_row, rolls in groups.items():
        depth = max(p.footprint_length_m for p in rolls)
        weight = sum(p.weight_kg for p in rolls)
        row_data.append((original_row, rolls, depth, weight))

    total_depth = sum(depth for _, _, depth, _ in row_data)
    if total_depth > equipment.internal_length_m + 1e-6:
        return False

    midpoint = equipment.internal_length_m / 2.0
    front_cursor = midpoint
    back_cursor = midpoint
    front_weight = 0
    back_weight = 0
    assigned: List[Tuple[float, List[PlacedRoll]]] = []

    for _, rolls, depth, weight in sorted(row_data, key=lambda x: (-x[3], -x[2])):
        can_front = front_cursor - depth >= -1e-6
        can_back = back_cursor + depth <= equipment.internal_length_m + 1e-6
        put_front = False
        if can_front and can_back:
            put_front = front_weight <= back_weight
        elif can_front:
            put_front = True
        elif not can_back:
            return False

        if put_front:
            front_cursor -= depth
            x_m = front_cursor
            front_weight += weight
        else:
            x_m = back_cursor
            back_cursor += depth
            back_weight += weight

        for p in rolls:
            p.x_m = max(0.0, x_m)
        assigned.append((x_m, rolls))

    for new_row, (_, rolls) in enumerate(sorted(assigned, key=lambda x: x[0]), start=1):
        for p in rolls:
            p.row = new_row

    return True


def plan_load(
    equipment: EquipmentProfile,
    inventory: List[RollItem],
    cfg: OptimizerConfig = OptimizerConfig(),
) -> LoadingPlan:
    expanded_all = expand_inventory(inventory)
    if not expanded_all:
        return LoadingPlan(
            equipment=equipment,
            placed=[],
            total_weight_kg=0,
            payload_utilization_pct=0.0,
            space_utilization_pct=0.0,
            floor_utilization_pct=0.0,
            weight_balance=_build_weight_balance(equipment, []),
            safety_checks=["PASS payload: no cargo.", "PASS dimensions: no cargo."],
            notes=["No inventory provided."],
            fifo_skips=[],
            remaining_inventory={},
        )

    dimension_skips: List[str] = []
    valid: List[RollItem] = []
    for item in _sort_fifo(expanded_all):
        ok, reason = _is_dimensionally_valid(equipment, item)
        if ok:
            valid.append(item)
        else:
            dimension_skips.append(f"{item.roll_id}: skipped ({reason})")

    remaining = _sort_fifo(valid)
    placed: List[PlacedRoll] = []
    notes: List[str] = []
    fifo_skips: List[str] = []
    total_weight = 0
    row = 1
    x_cursor_m = 0.0

    while remaining:
        if cfg.max_rows is not None and row > cfg.max_rows:
            break
        remaining_payload = equipment.max_payload_kg - total_weight
        if remaining_payload < cfg.min_payload_stop_kg:
            notes.append("Stopped because remaining payload is below configured useful minimum.")
            break

        base = _select_candidate(
            candidates=remaining,
            remaining_payload_kg=remaining_payload,
            max_diameter_m=equipment.internal_width_m,
            equipment=equipment,
            cfg=cfg,
            fifo_floor=remaining[0].received_date if remaining else None,
        )
        if base is None:
            notes.append("Stopped because no remaining roll can fit under the payload and dimension limits.")
            break

        row_depth_m = base.diameter_cm / 100.0
        if x_cursor_m + row_depth_m > equipment.internal_length_m + 1e-6:
            notes.append("Stopped because the next row would exceed available length.")
            break

        lanes = max(1, min(cfg.max_lanes_per_row, int(equipment.internal_width_m // max(0.01, row_depth_m))))
        if lanes <= 0:
            lanes = 1
        lane_width_m = equipment.internal_width_m / lanes

        row_placed = 0
        for lane_idx in range(lanes):
            remaining_payload = equipment.max_payload_kg - total_weight
            if remaining_payload < cfg.min_payload_stop_kg:
                break

            max_lane_diameter_m = min(row_depth_m, lane_width_m)
            candidate = _select_candidate(
                candidates=remaining,
                remaining_payload_kg=remaining_payload,
                max_diameter_m=max_lane_diameter_m,
                equipment=equipment,
                cfg=cfg,
                fifo_floor=remaining[0].received_date if remaining else None,
            )
            if candidate is None:
                continue

            lane = _lane_name(lane_idx, lanes)
            diameter_m = candidate.diameter_cm / 100.0
            height_m = candidate.width_cm / 100.0
            y_m = lane_idx * lane_width_m + max(0.0, (lane_width_m - diameter_m) / 2.0)

            stack_target = _stack_limit(equipment, candidate, cfg)
            current_level = 1
            placed.append(
                PlacedRoll(
                    roll_id=candidate.roll_id,
                    row=row,
                    lane=lane,
                    level=current_level,
                    diameter_cm=candidate.diameter_cm,
                    width_cm=candidate.width_cm,
                    weight_kg=candidate.weight_kg,
                    x_m=x_cursor_m,
                    y_m=y_m,
                    footprint_length_m=diameter_m,
                    footprint_width_m=diameter_m,
                    height_m=height_m,
                )
            )
            total_weight += candidate.weight_kg
            _remove_item(remaining, candidate)
            row_placed += 1

            while current_level < stack_target and remaining:
                remaining_payload = equipment.max_payload_kg - total_weight
                if remaining_payload < cfg.min_payload_stop_kg:
                    break
                stack_candidate = _select_candidate(
                    candidates=[
                        item
                        for item in remaining
                        if abs(item.diameter_cm - candidate.diameter_cm) <= 2.54
                        and abs(item.width_cm - candidate.width_cm) <= 2.54
                        and item.stackable
                    ],
                    remaining_payload_kg=remaining_payload,
                    max_diameter_m=diameter_m,
                    equipment=equipment,
                    cfg=cfg,
                    fifo_floor=remaining[0].received_date if remaining else None,
                )
                if stack_candidate is None:
                    break
                current_level += 1
                placed.append(
                    PlacedRoll(
                        roll_id=stack_candidate.roll_id,
                        row=row,
                        lane=lane,
                        level=current_level,
                        diameter_cm=stack_candidate.diameter_cm,
                        width_cm=stack_candidate.width_cm,
                        weight_kg=stack_candidate.weight_kg,
                        x_m=x_cursor_m,
                        y_m=y_m,
                        footprint_length_m=diameter_m,
                        footprint_width_m=diameter_m,
                        height_m=stack_candidate.width_cm / 100.0,
                    )
                )
                total_weight += stack_candidate.weight_kg
                _remove_item(remaining, stack_candidate)

        if row_placed == 0:
            notes.append("Stopped because no roll fit in the next generated row.")
            break
        x_cursor_m += row_depth_m
        row += 1

    placed_ids = {p.roll_id for p in placed}
    for item in valid:
        if item.roll_id in placed_ids:
            continue
        if total_weight + item.weight_kg > equipment.max_payload_kg:
            fifo_skips.append(f"{item.roll_id}: skipped because it would exceed payload.")
        else:
            fifo_skips.append(f"{item.roll_id}: remaining because no compatible space was available.")
    fifo_skips.extend(dimension_skips)

    if _rebalance_rows_longitudinal(equipment, placed):
        notes.append("Rebalanced row positions around the equipment midpoint to improve front/back weight distribution.")

    payload_pct = (total_weight / equipment.max_payload_kg * 100.0) if equipment.max_payload_kg else 0.0
    space_pct = _space_utilization_pct(equipment, placed)
    floor_pct = _floor_utilization_pct(equipment, placed)
    balance = _build_weight_balance(equipment, placed)
    safety_checks = _validation_notes(equipment, placed, total_weight, cfg)

    notes.insert(
        0,
        "Optimization priority: maximize roll volume and floor usage first, enforce payload as a hard limit, then apply FIFO as a tie-break.",
    )
    notes.append(
        f"Generated {len(placed)} placed roll(s), {row - 1} row(s), {space_pct}% cubic utilization, {floor_pct}% floor utilization."
    )

    return LoadingPlan(
        equipment=equipment,
        placed=placed,
        total_weight_kg=total_weight,
        payload_utilization_pct=round(payload_pct, 2),
        space_utilization_pct=space_pct,
        floor_utilization_pct=floor_pct,
        weight_balance=balance,
        safety_checks=safety_checks,
        notes=notes,
        fifo_skips=fifo_skips,
        remaining_inventory=_remaining_inventory(expanded_all, placed),
    )
