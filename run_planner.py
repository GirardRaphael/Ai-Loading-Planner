from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, date
from typing import Optional, List, Dict, Tuple

import pandas as pd

# -----------------------------
# Units
# -----------------------------
FT_TO_M = 0.3048
LB_TO_KG = 0.45359237
IN_TO_CM = 2.54

def inches_to_cm(x: float) -> float:
    return x * IN_TO_CM

def _to_date(x) -> Optional[date]:
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    if isinstance(x, str):
        s = x.strip()
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"):
            try:
                return datetime.strptime(s, fmt).date()
            except:
                pass
    return None

def _parse_inch(value) -> Optional[float]:
    """Handles: 34.5, '34.5 IN', '41 1/2', etc."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, (int, float)):
        return float(value)

    s = str(value).upper().replace("IN", "").strip()

    # "41 1/2"
    m = re.match(r"^\s*(\d+)\s+(\d+)\/(\d+)\s*$", s)
    if m:
        return float(m.group(1)) + float(m.group(2)) / float(m.group(3))

    # "34.5"
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*$", s)
    if m:
        return float(m.group(1))

    return None

# -----------------------------
# Equipment profiles
# -----------------------------
@dataclass(frozen=True)
class EquipmentProfile:
    name: str
    length_ft: float
    width_ft: float
    height_ft: float
    max_payload_kg: int

    @property
    def length_m(self) -> float:
        return self.length_ft * FT_TO_M

    @property
    def width_m(self) -> float:
        return self.width_ft * FT_TO_M

    @property
    def height_m(self) -> float:
        return self.height_ft * FT_TO_M

EQUIPMENT: Dict[str, EquipmentProfile] = {
    "40FT_CONTAINER": EquipmentProfile(
        name="40FT_CONTAINER",
        length_ft=40, width_ft=8, height_ft=8,
        max_payload_kg=26000
    ),
    "53FT_TRAILER": EquipmentProfile(
        name="53FT_TRAILER",
        length_ft=53, width_ft=8, height_ft=8,
        max_payload_kg=int(42500 * LB_TO_KG)  # 19,277 kg
    ),
}

# -----------------------------
# Domain models
# -----------------------------
@dataclass(frozen=True)
class RollItem:
    roll_id: str
    product_code: str
    grade: str
    diameter_cm: float
    width_cm: float
    weight_kg: int           # per roll
    received_date: date
    qty: int                 # number of rolls available

@dataclass
class PlacedRoll:
    roll_id: str
    row: int
    lane: str
    level: int
    weight_kg: int
    diameter_cm: float
    width_cm: float

@dataclass
class LoadingPlan:
    equipment: EquipmentProfile
    placed: List[PlacedRoll]
    total_weight_kg: int
    payload_utilization_pct: float
    fifo_skips: List[str]
    decision_log: List[str]

# -----------------------------
# Reading & parsing the XLS (block-based)
# -----------------------------
def read_xls_raw(path: str) -> pd.DataFrame:
    return pd.read_excel(path, sheet_name=0, header=None, engine="xlrd")

def find_product_blocks(df: pd.DataFrame) -> List[int]:
    starts = []
    for r in range(len(df)):
        v = df.iat[r, 1] if df.shape[1] > 1 else None
        if isinstance(v, str) and v.strip().lower().startswith("produit"):
            # sometimes it's "Produit :" in same cell
            starts.append(r)
        elif v == "Produit :":
            starts.append(r)
    # de-dup near matches
    starts = sorted(set(starts))
    return starts

def _safe_cell(df: pd.DataFrame, r: int, c: int):
    if 0 <= r < len(df) and 0 <= c < df.shape[1]:
        return df.iat[r, c]
    return None

def parse_dims_from_product_text(text: str) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """
    Extract bw, diam(in), width(in) from things like '28-50-34.5' in the product line.
    Returns: (bw_lb, diam_in, width_in)
    """
    if not isinstance(text, str):
        return None, None, None

    m = re.search(r"(\d+)\s*-\s*(\d+(?:\.\d+)?)\s*-\s*([\d\.]+)", text)
    if not m:
        return None, None, None
    bw = float(m.group(1))
    diam_in = float(m.group(2))
    width_in = float(m.group(3))
    return bw, diam_in, width_in

def find_header_row_in_block(df: pd.DataFrame, start: int, end: int) -> Optional[int]:
    """
    Look for the row that contains the column headers like 'Remorque', 'Lot', 'Commande', etc.
    """
    for r in range(start, end):
        row_vals = [df.iat[r, c] for c in range(df.shape[1])]
        joined = " | ".join([str(x) for x in row_vals if isinstance(x, str)])
        if "Remorque" in joined or "Lot" in joined or "Commande" in joined:
            return r
    return None

def map_header_columns(df: pd.DataFrame, header_row: int) -> Dict[str, int]:
    """
    Create a best-effort mapping from header text -> column index.
    """
    mapping: Dict[str, int] = {}
    for c in range(df.shape[1]):
        v = df.iat[header_row, c]
        if isinstance(v, str):
            key = v.strip().lower()
            if key:
                mapping[key] = c
    return mapping

def find_first_data_row(df: pd.DataFrame, header_row: int, end: int) -> Optional[int]:
    """
    Find first row after header that looks like real data (not empty and not repeating header).
    """
    for r in range(header_row + 1, end):
        # Heuristic: trailer/remorque value often exists early in row
        row_nonempty = any(pd.notna(df.iat[r, c]) for c in range(min(10, df.shape[1])))
        if row_nonempty:
            # Avoid repeated header row
            if df.iat[r, 2] != "Remorque":
                return r
    return None

def find_col(mapping: Dict[str, int], candidates: List[str]) -> Optional[int]:
    for cand in candidates:
        if cand in mapping:
            return mapping[cand]
    return None

def parse_block(df: pd.DataFrame, start: int, end: int) -> Optional[RollItem]:
    """
    Parse ONE product block -> RollItem (qty + weight per roll)
    """
    # Try to capture product/grade text from the start row and nearby cells
    # We scan a few columns for the richest string.
    product_text = None
    for c in range(df.shape[1]):
        v = _safe_cell(df, start, c)
        if isinstance(v, str) and ("/" in v or "-" in v) and len(v) > 10:
            product_text = v.strip()
            break

    # If the file uses 'Produit :' in col 1 and actual product in col 6 (common in your layout)
    if product_text is None:
        v = _safe_cell(df, start, 6)
        if isinstance(v, str):
            product_text = v.strip()

    grade = ""
    v_grade = _safe_cell(df, start, 20)
    if isinstance(v_grade, str):
        grade = v_grade.strip()

    if not product_text:
        return None

    # product_code: take the part before "/" if present
    product_code = product_text.split("/")[0].strip()

    # BW/DIAM/LARGEUR: locate row where first col is "BW"
    bw_lb = None
    diam_cm = None
    width_cm = None

    for r in range(start, end):
        v = _safe_cell(df, r, 1)
        if v == "BW":
            # BW value often around col 9
            bw_cell = _safe_cell(df, r, 9)
            if bw_cell is not None:
                bw_lb = float(str(bw_cell).upper().replace("LB", "").strip())

            diam_in = _parse_inch(_safe_cell(df, r, 25))
            width_in = _parse_inch(_safe_cell(df, r, 43))

            if diam_in is not None:
                diam_cm = inches_to_cm(diam_in)
            if width_in is not None:
                width_cm = inches_to_cm(width_in)
            break

    # fallback: parse from product text "28-50-34.5"
    if diam_cm is None or width_cm is None:
        bw2, diam_in2, width_in2 = parse_dims_from_product_text(product_text)
        if bw_lb is None and bw2 is not None:
            bw_lb = bw2
        if diam_cm is None and diam_in2 is not None:
            diam_cm = inches_to_cm(diam_in2)
        if width_cm is None and width_in2 is not None:
            width_cm = inches_to_cm(width_in2)

    # Find header + first data row for qty/weight/date/lot
    header_row = find_header_row_in_block(df, start, end)
    if header_row is None:
        return None

    mapping = map_header_columns(df, header_row)
    data_row = find_first_data_row(df, header_row, end)
    if data_row is None:
        return None

    # Best-effort columns
    col_lot = find_col(mapping, ["lot"])
    col_commande = find_col(mapping, ["commande", "order"])
    col_date = find_col(mapping, ["date", "date réception", "date reception", "reception"])
    col_qty = find_col(mapping, ["nb", "nb rouleaux", "quantité", "qte", "qty"])
    col_weight = find_col(mapping, ["poids", "lbs", "poids lbs", "weight", "total lbs"])

    # If headers are not reliable, fallback to known positions (based on your file style)
    lot = _safe_cell(df, data_row, col_lot) if col_lot is not None else _safe_cell(df, data_row, 11)
    order = _safe_cell(df, data_row, col_commande) if col_commande is not None else _safe_cell(df, data_row, 13)

    received = _to_date(_safe_cell(df, data_row, col_date)) if col_date is not None else _to_date(_safe_cell(df, data_row, 23))

    # qty might be in different columns depending on sheet formatting; try header first then fallbacks
    qty_rolls = None
    if col_qty is not None:
        vq = _safe_cell(df, data_row, col_qty)
        if pd.notna(vq):
            qty_rolls = int(float(vq))
    if qty_rolls is None:
        for c in (46, 40, 44, 57):
            vq = _safe_cell(df, data_row, c)
            if vq is not None and pd.notna(vq):
                try:
                    qty_rolls = int(float(vq))
                    break
                except:
                    pass

    # weight total lbs
    weight_lbs_total = None
    if col_weight is not None:
        vw = _safe_cell(df, data_row, col_weight)
        if vw is not None and pd.notna(vw):
            try:
                weight_lbs_total = float(str(vw).replace(",", "").strip())
            except:
                pass
    if weight_lbs_total is None:
        for c in (64, 65, 63):
            vw = _safe_cell(df, data_row, c)
            if vw is not None and pd.notna(vw):
                try:
                    weight_lbs_total = float(str(vw).replace(",", "").strip())
                    break
                except:
                    pass

    if not qty_rolls or not weight_lbs_total or not diam_cm or not width_cm:
        return None

    weight_kg_per_roll = int(round((weight_lbs_total / qty_rolls) * LB_TO_KG))
    if received is None:
        # If missing, default to a very old date so FIFO doesn't break
        received = date(2000, 1, 1)

    # Make roll_id stable & readable
    roll_id = f"{product_code}|LOT:{lot}|ORD:{order}"

    return RollItem(
        roll_id=str(roll_id),
        product_code=str(product_code),
        grade=str(grade),
        diameter_cm=float(diam_cm),
        width_cm=float(width_cm),
        weight_kg=weight_kg_per_roll,
        received_date=received,
        qty=int(qty_rolls),
    )

def load_inventory(path: str) -> List[RollItem]:
    df = read_xls_raw(path)
    starts = find_product_blocks(df)

    items: List[RollItem] = []
    for i, s in enumerate(starts):
        e = starts[i + 1] if i + 1 < len(starts) else len(df)
        item = parse_block(df, s, e)
        if item:
            items.append(item)

    return items

# -----------------------------
# Optimizer (space-first, weight hard constraint, FIFO tie-break)
# -----------------------------
LANES = ["L", "C", "R"]

def roll_volume_m3(diameter_cm: float, width_cm: float) -> float:
    d = diameter_cm / 100.0
    w = width_cm / 100.0
    r = d / 2.0
    return math.pi * r * r * w

def expand_qty(items: List[RollItem]) -> List[RollItem]:
    expanded: List[RollItem] = []
    for it in items:
        for k in range(it.qty):
            expanded.append(RollItem(
                roll_id=f"{it.roll_id}#{k+1}" if it.qty > 1 else it.roll_id,
                product_code=it.product_code,
                grade=it.grade,
                diameter_cm=it.diameter_cm,
                width_cm=it.width_cm,
                weight_kg=it.weight_kg,
                received_date=it.received_date,
                qty=1
            ))
    return expanded

def pick_best(remaining: List[RollItem], current_weight: int, max_payload: int) -> Optional[RollItem]:
    best = None
    best_score = -1.0

    for it in remaining:
        if current_weight + it.weight_kg > max_payload:
            continue  # HARD constraint

        score = roll_volume_m3(it.diameter_cm, it.width_cm)  # maximize space (volume)

        if score > best_score:
            best_score = score
            best = it
        elif best is not None and abs(score - best_score) < 1e-9:
            # FIFO tie-break
            if it.received_date < best.received_date:
                best = it

    return best

def generate_plan(equipment: EquipmentProfile, inventory: List[RollItem]) -> LoadingPlan:
    decision_log: List[str] = []
    fifo_skips: List[str] = []

    items = expand_qty(inventory)

    # FIFO base order (used only for tie-breaks + skip reporting)
    items.sort(key=lambda x: x.received_date)

    # Simple “slot” model: rows x lanes, no stacking yet (can add later).
    # Estimate rows by average diameter so it adapts 40' vs 53'
    avg_diam_m = (sum(i.diameter_cm for i in items) / max(1, len(items))) / 100.0
    if avg_diam_m <= 0:
        max_rows = 1
    else:
        max_rows = max(1, int(equipment.length_m // avg_diam_m))

    # Limit lanes to 3 for now (Row L/C/R). Later we can compute lanes based on container width and diameter.
    lanes_per_row = 3
    max_slots = max_rows * lanes_per_row

    remaining = items[:]
    placed: List[PlacedRoll] = []
    total_weight = 0

    for slot in range(max_slots):
        row = (slot // lanes_per_row) + 1
        lane = LANES[slot % lanes_per_row]

        candidate = pick_best(remaining, total_weight, equipment.max_payload_kg)
        if candidate is None:
            decision_log.append("Stop: no remaining roll fits under payload limit.")
            break

        # Place it
        placed.append(PlacedRoll(
            roll_id=candidate.roll_id,
            row=row,
            lane=lane,
            level=1,
            weight_kg=candidate.weight_kg,
            diameter_cm=candidate.diameter_cm,
            width_cm=candidate.width_cm,
        ))
        total_weight += candidate.weight_kg
        remaining.remove(candidate)

        decision_log.append(
            f"Placed {candidate.roll_id} at Row {row} {lane}: "
            f"{candidate.weight_kg}kg, Ø{candidate.diameter_cm:.1f}cm, W{candidate.width_cm:.1f}cm."
        )

    # Everything not loaded is “skipped/remaining”
    loaded_ids = set(p.roll_id for p in placed)
    for it in items:
        if it.roll_id not in loaded_ids:
            # explain common reason
            if total_weight + it.weight_kg > equipment.max_payload_kg:
                fifo_skips.append(f"{it.roll_id}: skipped (payload would exceed limit)")
            else:
                fifo_skips.append(f"{it.roll_id}: skipped (no slot available)")

    payload_pct = (total_weight / equipment.max_payload_kg * 100) if equipment.max_payload_kg else 0.0

    return LoadingPlan(
        equipment=equipment,
        placed=placed,
        total_weight_kg=total_weight,
        payload_utilization_pct=round(payload_pct, 2),
        fifo_skips=fifo_skips,
        decision_log=decision_log
    )

# -----------------------------
# Output: Loading Sheet
# -----------------------------
def format_loading_sheet(plan: LoadingPlan) -> str:
    eq = plan.equipment
    lines: List[str] = []

    lines.append("=== LOADING SHEET ===")
    lines.append(f"Equipment: {eq.name} ({eq.length_ft}x{eq.width_ft}x{eq.height_ft} ft)")
    lines.append(f"Max Payload: {eq.max_payload_kg:,} kg")
    lines.append(f"Loaded: {plan.total_weight_kg:,} kg ({plan.payload_utilization_pct}%)")
    lines.append("")

    lines.append("=== PLACEMENT MAP (Rows nose -> doors) ===")
    # group
    rows: Dict[int, Dict[str, List[PlacedRoll]]] = {}
    for p in plan.placed:
        rows.setdefault(p.row, {}).setdefault(p.lane, []).append(p)
    for r in sorted(rows.keys()):
        parts = []
        for lane in ["L", "C", "R"]:
            stack = rows[r].get(lane, [])
            if stack:
                s = ",".join([f"{x.roll_id}" for x in stack])
                parts.append(f"{lane}=[{s}]")
            else:
                parts.append(f"{lane}=[ ]")
        lines.append(f"Row {r:02d}: " + " | ".join(parts))
    lines.append("")

    lines.append("=== LOADING SEQUENCE (Operator) ===")
    lines.append("1) Load Row 01: L then C then R.")
    lines.append("2) Continue row-by-row toward the doors.")
    lines.append("3) Apply chocks/straps per your SOP after every 2–3 rows.")
    lines.append("")

    lines.append("=== PICK LIST (Loaded Rolls) ===")
    for p in sorted(plan.placed, key=lambda x: (x.row, x.lane, x.level)):
        lines.append(
            f"- {p.roll_id} | {p.weight_kg}kg | Ø{p.diameter_cm:.1f}cm | W{p.width_cm:.1f}cm | Row {p.row} {p.lane}"
        )
    lines.append("")

    lines.append("=== DECISION LOG (Why/How) ===")
    for msg in plan.decision_log[:80]:
        lines.append(f"- {msg}")
    if len(plan.decision_log) > 80:
        lines.append(f"... ({len(plan.decision_log)-80} more)")
    lines.append("")

    lines.append("=== REMAINING / SKIPS ===")
    if plan.fifo_skips:
        for s in plan.fifo_skips[:80]:
            lines.append(f"- {s}")
        if len(plan.fifo_skips) > 80:
            lines.append(f"... ({len(plan.fifo_skips)-80} more)")
    else:
        lines.append("- None")

    return "\n".join(lines)

# -----------------------------
# Main
# -----------------------------
if __name__ == "__main__":
    import argparse
    import os

    parser = argparse.ArgumentParser(description="Generate a loading sheet from XLS inventory.")
    parser.add_argument(
        "--path",
        default="data/InventaireCSLRouleaux.xls",
        help="Path to the XLS inventory file.",
    )
    parser.add_argument(
        "--equipment",
        default="40FT_CONTAINER",
        choices=["40FT_CONTAINER", "53FT_TRAILER"],
        help="Equipment profile to use.",
    )
    args = parser.parse_args()
    PATH = args.path

    equipment = EQUIPMENT[args.equipment]
    if not os.path.exists(PATH):
        raise SystemExit(f"Inventory file not found: {PATH}. Provide --path to a valid XLS file.")

    inventory = load_inventory(PATH)
    if not inventory:
        raise SystemExit("No inventory parsed. Check sheet name/structure or header detection rules.")

    # Quick sanity print
    print(f"Parsed inventory items: {len(inventory)}")
    print("Example item:", inventory[0])

    plan = generate_plan(equipment, inventory)
    print(format_loading_sheet(plan))
