from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import List, Optional

import pandas as pd

from .models import RollItem

LB_TO_KG = 0.45359237
IN_TO_CM = 2.54


def _safe_cell(df: pd.DataFrame, row: int, col: int):
    if 0 <= row < len(df) and 0 <= col < df.shape[1]:
        return df.iat[row, col]
    return None


def _is_blank(value) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return str(value).strip() == ""


def _text(value) -> str:
    return "" if _is_blank(value) else str(value).strip()


def _to_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return pd.to_datetime(value).date()
    except Exception:
        return date(2000, 1, 1)


def _parse_fraction_or_float(value) -> Optional[float]:
    if _is_blank(value):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    raw = str(value).upper().replace("IN", "").replace("CM", "").strip()
    raw = raw.replace(",", ".")
    m = re.match(r"^(\d+(?:\.\d+)?)\s+(\d+)\/(\d+)$", raw)
    if m:
        return float(m.group(1)) + float(m.group(2)) / float(m.group(3))
    m = re.match(r"^(\d+)\/(\d+)$", raw)
    if m:
        return float(m.group(1)) / float(m.group(2))
    m = re.search(r"\d+(?:\.\d+)?", raw)
    if m:
        return float(m.group(0))
    return None


def _normalize_dimension(value, unit_hint: str) -> Optional[float]:
    parsed = _parse_fraction_or_float(value)
    if parsed is None or parsed <= 0:
        return None
    unit = unit_hint.upper()
    if "IN" in unit:
        return parsed * IN_TO_CM
    if "CM" in unit:
        return parsed
    # Infer inches for small paper-roll values, cm otherwise.
    return parsed * IN_TO_CM if parsed <= 70 else parsed


def _find_next_product_row(df: pd.DataFrame, start_row: int) -> int:
    for row in range(start_row + 1, len(df)):
        if _text(_safe_cell(df, row, 1)).lower().startswith("produit"):
            return row
    return len(df)


def _find_product_rows(df: pd.DataFrame) -> List[int]:
    rows: List[int] = []
    for row in range(len(df)):
        if _text(_safe_cell(df, row, 1)).lower().startswith("produit"):
            rows.append(row)
    return rows


def _parse_product_text(df: pd.DataFrame, product_row: int) -> str:
    for col in (6, 18, 58):
        value = _text(_safe_cell(df, product_row, col))
        if value:
            return value
    for col in range(df.shape[1]):
        value = _text(_safe_cell(df, product_row, col))
        if "/" in value or "-" in value:
            return value
    return f"PRODUCT_ROW_{product_row}"


def _parse_dimensions(df: pd.DataFrame, start_row: int, end_row: int) -> tuple[Optional[float], Optional[float]]:
    def nearest_value_after(row_idx: int, label_col: int) -> tuple[object, str]:
        for offset in range(1, 13):
            value = _safe_cell(df, row_idx, label_col + offset)
            if _is_blank(value):
                continue
            unit = _text(_safe_cell(df, row_idx, label_col + offset + 1))
            return value, unit
        return None, ""

    for row in range(start_row, min(end_row, start_row + 8)):
        joined = " ".join(_text(_safe_cell(df, row, col)).upper() for col in range(df.shape[1]))
        if "DIAM" not in joined:
            continue
        diameter_cm = None
        width_cm = None
        for col in range(df.shape[1]):
            label = _text(_safe_cell(df, row, col)).upper()
            if "DIAM" in label:
                value, unit = nearest_value_after(row, col)
                diameter_cm = _normalize_dimension(value, unit)
            if "LARGEUR" in label or "FORMAT" in label:
                value, unit = nearest_value_after(row, col)
                width_cm = _normalize_dimension(value, unit)
        if diameter_cm and width_cm:
            return diameter_cm, width_cm

    product_text = _parse_product_text(df, start_row)
    m = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*/\s*([\d\s/\.]+)", product_text)
    if m:
        diameter = _parse_fraction_or_float(m.group(2))
        width = _parse_fraction_or_float(m.group(3))
        if diameter is not None and width is not None:
            return diameter, width
    m = re.search(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*-\s*([\d\s/\.]+)", product_text)
    if not m:
        return None, None
    diameter = _parse_fraction_or_float(m.group(2))
    width = _parse_fraction_or_float(m.group(3))
    if diameter is None or width is None:
        return None, None
    return diameter * IN_TO_CM, width * IN_TO_CM


def _looks_like_inventory_line(df: pd.DataFrame, row: int) -> bool:
    trailer = _text(_safe_cell(df, row, 2))
    lot = _text(_safe_cell(df, row, 11))
    order = _text(_safe_cell(df, row, 13))
    if not trailer or trailer.lower().startswith("remorque"):
        return False
    if "sous total" in " ".join(_text(_safe_cell(df, row, c)).lower() for c in range(min(df.shape[1], 40))):
        return False
    return bool(lot and order and re.search(r"\d{4}", _text(_safe_cell(df, row, 23))))


def _parse_int(value) -> Optional[int]:
    parsed = _parse_fraction_or_float(value)
    if parsed is None:
        return None
    return int(round(parsed))


def _parse_weight_kg_per_roll(df: pd.DataFrame, row: int, qty: int) -> Optional[int]:
    weight_total = _parse_fraction_or_float(_safe_cell(df, row, 64))
    unit = _text(_safe_cell(df, row, 68)).upper()
    if weight_total is None:
        for col in range(58, min(df.shape[1], 70)):
            possible = _parse_fraction_or_float(_safe_cell(df, row, col))
            next_text = _text(_safe_cell(df, row, col + 1)).upper()
            if possible and next_text in {"KG", "LB", "LBS"}:
                weight_total = possible
                unit = next_text
                break
    if weight_total is None or qty <= 0:
        return None
    if unit in {"LB", "LBS"}:
        weight_total *= LB_TO_KG
    return int(round(weight_total / qty))


def load_inventory_from_xls(path: str) -> List[RollItem]:
    df = pd.read_excel(path, sheet_name=0, header=None, engine="xlrd")
    items: List[RollItem] = []

    product_rows = _find_product_rows(df)
    for idx, product_row in enumerate(product_rows):
        end_row = product_rows[idx + 1] if idx + 1 < len(product_rows) else _find_next_product_row(df, product_row)
        product_text = _parse_product_text(df, product_row)
        product_code = product_text.split("/")[0].strip()
        diameter_cm, width_cm = _parse_dimensions(df, product_row, end_row)
        if not diameter_cm or not width_cm:
            continue

        for row in range(product_row, end_row):
            if not _looks_like_inventory_line(df, row):
                continue
            qty = _parse_int(_safe_cell(df, row, 46))
            if not qty:
                qty = _parse_int(_safe_cell(df, row, 57))
            if not qty or qty <= 0:
                continue
            weight_kg = _parse_weight_kg_per_roll(df, row, qty)
            if not weight_kg:
                continue

            lot = _text(_safe_cell(df, row, 11))
            order = _text(_safe_cell(df, row, 13))
            trailer = _text(_safe_cell(df, row, 2))
            received = _to_date(_safe_cell(df, row, 23))
            roll_id = f"{product_code}|LOT:{lot}|ORD:{order}|TR:{trailer}"

            items.append(
                RollItem(
                    roll_id=roll_id,
                    diameter_cm=round(float(diameter_cm), 2),
                    width_cm=round(float(width_cm), 2),
                    weight_kg=int(weight_kg),
                    received_date=received,
                    qty=int(qty),
                    stackable=True,
                    max_stack=3,
                    handling_notes=product_text,
                )
            )

    items.sort(key=lambda x: (x.received_date, x.roll_id))
    return items
