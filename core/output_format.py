from __future__ import annotations

from collections import defaultdict
from typing import Dict, List

from .models import LoadingPlan, PlacedRoll


def build_row_map(plan: LoadingPlan) -> Dict[int, Dict[str, List[PlacedRoll]]]:
    row_map: Dict[int, Dict[str, List[PlacedRoll]]] = defaultdict(lambda: defaultdict(list))
    for p in plan.placed:
        row_map[p.row][p.lane].append(p)
    for row in row_map:
        for lane in row_map[row]:
            row_map[row][lane].sort(key=lambda x: x.level)
    return row_map


def _base_roll_id(expanded_roll_id: str) -> str:
    parts = str(expanded_roll_id).rsplit("#", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return parts[0]
    return str(expanded_roll_id)


def _format_stack(stack: List[PlacedRoll]) -> str:
    if not stack:
        return "[ ]"
    ids = [f"{p.roll_id}@{p.level}" if len(stack) > 1 else p.roll_id for p in stack]
    return "[" + ", ".join(ids) + "]"


def _lane_order(row_map: Dict[int, Dict[str, List[PlacedRoll]]]) -> List[str]:
    lanes = sorted({lane for rows in row_map.values() for lane in rows.keys()})
    preferred = ["L", "C", "R"]
    if all(lane in preferred for lane in lanes):
        return [lane for lane in preferred if lane in lanes]
    return lanes


def _used_counts(plan: LoadingPlan) -> Dict[str, int]:
    used: Dict[str, int] = {}
    for p in plan.placed:
        base_id = _base_roll_id(p.roll_id)
        used[base_id] = used.get(base_id, 0) + 1
    return used


def format_loading_sheet(plan: LoadingPlan) -> str:
    eq = plan.equipment
    row_map = build_row_map(plan)
    lanes = _lane_order(row_map) or ["L", "C", "R"]
    lines: List[str] = []

    lines.append("=== LOADING PLAN ===")
    lines.append(f"Equipment: {eq.name} ({eq.internal_length_ft:g} ft x {eq.internal_width_ft:g} ft x {eq.internal_height_ft:g} ft)")
    lines.append(f"Max Payload: {eq.max_payload_kg:,} kg")
    lines.append(f"Total Rolls Used: {len(plan.placed)}")
    lines.append(f"Total Weight: {plan.total_weight_kg:,} kg")
    lines.append(f"Payload Utilization: {plan.payload_utilization_pct}%")
    lines.append(f"Space Utilization: {plan.space_utilization_pct}%")
    lines.append(f"Floor Utilization: {plan.floor_utilization_pct}%")
    lines.append(
        "Weight Balance: "
        f"front {plan.weight_balance.get('front_pct', 0)}% / "
        f"back {plan.weight_balance.get('back_pct', 0)}% "
        f"(delta {plan.weight_balance.get('front_back_delta_pct', 0)}%)"
    )
    lines.append("")

    lines.append("=== SAFETY CHECKS ===")
    for check in plan.safety_checks:
        lines.append(f"- {check}")
    lines.append("")

    lines.append("=== PLACEMENT MAP (Rows nose -> doors) ===")
    header = "Row | " + " | ".join(lanes)
    lines.append(header)
    lines.append("-" * len(header))
    if not row_map:
        lines.append("  - | " + " | ".join("[ ]" for _ in lanes))
    for row in sorted(row_map.keys()):
        parts = [_format_stack(row_map[row].get(lane, [])) for lane in lanes]
        lines.append(f"{row:>3} | " + " | ".join(parts))
    lines.append("")

    lines.append("=== LOADING SEQUENCE ===")
    if not row_map:
        lines.append("- No rolls assigned.")
    else:
        for row in sorted(row_map.keys()):
            lane_steps = []
            for lane in lanes:
                stack = row_map[row].get(lane, [])
                if stack:
                    levels = ", ".join(f"{p.roll_id} level {p.level}" for p in stack)
                    lane_steps.append(f"{lane}: {levels}")
            if lane_steps:
                lines.append(f"- Row {row}: " + " | ".join(lane_steps))
        lines.append("- Install blocking/chocks and straps per company SOP. Re-check door clearance before release.")
    lines.append("")

    lines.append("=== PRODUCTS / ROLLS USED ===")
    used = _used_counts(plan)
    if not used:
        lines.append("- None")
    else:
        for rid, qty in sorted(used.items()):
            lines.append(f"- {rid}: {qty} roll(s)")
    lines.append("")

    lines.append("=== DETAILED PICK LIST ===")
    if not plan.placed:
        lines.append("- None")
    else:
        for p in sorted(plan.placed, key=lambda x: (x.row, x.lane, x.level, x.roll_id)):
            lines.append(
                f"- {p.roll_id} | row {p.row} {p.lane} level {p.level} | "
                f"{p.weight_kg} kg | diameter {p.diameter_cm:.1f} cm | height {p.width_cm:.1f} cm"
            )
    lines.append("")

    lines.append("=== REMAINING INVENTORY SUMMARY ===")
    if not plan.remaining_inventory:
        lines.append("- None")
    else:
        for rid, qty in sorted(plan.remaining_inventory.items()):
            lines.append(f"- {rid}: {qty} roll(s)")
    lines.append("")

    lines.append("=== PLANNER NOTES ===")
    for note in plan.notes:
        lines.append(f"- {note}")

    return "\n".join(lines)
