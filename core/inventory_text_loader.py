from __future__ import annotations

import re
from datetime import date, timedelta
from typing import List, Optional, Tuple

LB_TO_KG = 0.45359237
IN_TO_CM = 2.54


def _to_cm(value: float, unit: str) -> float:
    return value * IN_TO_CM if unit == "in" else value


def _to_kg(value: float, unit: str) -> float:
    return value * LB_TO_KG if unit == "lb" else value


def _parse_fraction_or_float(s: str) -> Optional[float]:
    s = s.strip().replace(",", ".")
    m = re.match(r"^(\d+)\s+(\d+)/(\d+)$", s)
    if m:
        return float(m.group(1)) + float(m.group(2)) / float(m.group(3))
    m = re.match(r"^(\d+(?:\.\d+)?)$", s)
    if m:
        return float(m.group(1))
    return None


def _parse_product_dims_cm(product_text: str) -> Tuple[Optional[float], Optional[float]]:
    t = product_text.strip()

    m = re.search(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*-\s*([\d\s/\.]+)", t)
    if m:
        diam = _parse_fraction_or_float(m.group(2)) or float(m.group(2))
        width = _parse_fraction_or_float(m.group(3).strip())
        if width is None:
            try:
                width = float(m.group(3).strip())
            except ValueError:
                width = None
        if diam is not None and width is not None:
            return _to_cm(diam, "in"), _to_cm(width, "in")

    # SBF style: 62.0/114.3/127.5/... (cm)
    m = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", t)
    if m:
        return float(m.group(2)), float(m.group(3))

    return None, None


def _extract_product_line(block: str) -> str:
    for line in [x.strip() for x in block.splitlines() if x.strip()]:
        if "/" in line and ("SCF" in line or "SBF" in line or "-" in line):
            return line
    return ""


def _parse_number_with_unit(raw: str) -> Tuple[Optional[float], Optional[str]]:
    s = raw.strip().lower().replace(",", ".")
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*([a-z\"]+)?", s)
    if not m:
        return None, None
    val = float(m.group(1))
    unit = (m.group(2) or "").strip()
    return val, unit


def _normalize_diameter_cm(raw: str) -> Optional[float]:
    val, unit = _parse_number_with_unit(raw)
    if val is None or val <= 0:
        return None
    if unit in {"cm", "centimeter", "centimeters"}:
        return val
    if unit in {"in", "inch", "inches", "\""}:
        return _to_cm(val, "in")
    # No explicit unit: infer
    return _to_cm(val, "in") if val <= 70 else val


def _normalize_weight_kg(raw: str) -> Optional[float]:
    val, unit = _parse_number_with_unit(raw)
    if val is None or val <= 0:
        return None
    if unit in {"kg", "kgs"}:
        return val
    if unit in {"lb", "lbs"}:
        return _to_kg(val, "lb")
    # default assume kg in this simple format
    return val


def _load_simple_kv_records_from_text(text: str) -> List[dict]:
    """
    Supports repeated blocks in format:
    Product=
    Diameter=
    age=
    Weigth=   (kept typo-tolerant)
    quantity=
    """
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    if not any("=" in l for l in lines):
        return []

    records: List[dict] = []
    current: dict = {}
    today = date.today()
    counter = 1

    def flush_current():
        nonlocal counter
        if not current:
            return
        product = str(current.get("product", "")).strip()
        if not product:
            return
        diam_cm = _normalize_diameter_cm(str(current.get("diameter", "")))
        weight_kg = _normalize_weight_kg(str(current.get("weight", "")))
        qty = current.get("quantity")
        age_days = current.get("age")
        if diam_cm is None or weight_kg is None or qty is None:
            return
        try:
            qty_i = max(1, int(float(qty)))
        except (TypeError, ValueError):
            return
        try:
            age_i = max(0, int(float(age_days))) if age_days is not None else 0
        except (TypeError, ValueError):
            age_i = 0
        received = today - timedelta(days=age_i)
        # width is not provided in this format; default to diameter.
        width_cm = diam_cm
        product_code = product.split("/")[0].strip()
        records.append(
            {
                "roll_id": f"{product_code}|LOT:TEXT{counter:05d}|ORD:TEXT{counter:05d}",
                "product_text": product,
                "product_code": product_code,
                "grade": "",
                "bw_lb": None,
                "diameter_cm": float(diam_cm),
                "width_cm": float(width_cm),
                "received_date": received,
                "trailer": "",
                "lot": f"TEXT{counter:05d}",
                "order": f"TEXT{counter:05d}",
                "qty_rolls": qty_i,
                "weight_kg_per_roll": float(weight_kg),
                "weight_total": float(weight_kg * qty_i),
                "weight_unit": "kg",
            }
        )
        counter += 1

    for line in lines:
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        k = key.strip().lower()
        v = value.strip()

        if k == "product":
            flush_current()
            current = {"product": v}
            continue
        if not current:
            continue
        if k == "diameter":
            current["diameter"] = v
        elif k in {"age", "âge"}:
            current["age"] = v
        elif k in {"weight", "weigth"}:
            current["weight"] = v
        elif k in {"quantity", "qty"}:
            current["quantity"] = v

    flush_current()
    return records


def load_inventory_records_from_text(text: str) -> List[dict]:
    simple = _load_simple_kv_records_from_text(text)
    if simple:
        return simple

    blocks = [b for b in re.split(r"\bProduit\s*:\s*", text, flags=re.IGNORECASE) if b.strip()]
    records: List[dict] = []

    for block in blocks:
        product_text = _extract_product_line(block)
        if not product_text:
            continue
        product_code = product_text.split("/")[0].strip()
        diam_cm, width_cm = _parse_product_dims_cm(product_text)
        if diam_cm is None or width_cm is None:
            continue

        tokens = [x.strip() for x in block.splitlines() if x.strip()]
        for i, tok in enumerate(tokens):
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", tok):
                continue

            received = date.fromisoformat(tok)
            prev = tokens[max(0, i - 12):i]
            num_prev = [p for p in prev if re.match(r"^\d{8}$", p)]
            if len(num_prev) < 2:
                continue
            lot = num_prev[-2]
            order = num_prev[-1]

            # qty: first 1..200 in next 20 tokens
            qty = None
            future = tokens[i + 1:i + 40]
            for f in future:
                if re.match(r"^\d+(?:\.\d+)?$", f):
                    n = float(f)
                    if 1 <= n <= 200:
                        qty = int(n)
                        break
            if qty is None:
                continue

            # weight and unit: first number followed by KG/LBS
            weight_total = None
            unit = None
            for j in range(i + 1, min(len(tokens) - 1, i + 80)):
                if re.match(r"^\d+(?:\.\d+)?$", tokens[j]) and tokens[j + 1].upper() in {"KG", "LBS", "LB"}:
                    weight_total = float(tokens[j])
                    unit = tokens[j + 1].upper()
                    break
            if weight_total is None or unit is None:
                continue
            if unit != "KG":
                continue

            weight_kg_per_roll = weight_total / qty
            records.append(
                {
                    "roll_id": f"{product_code}|LOT:{lot}|ORD:{order}",
                    "product_text": product_text,
                    "product_code": product_code,
                    "grade": "",
                    "bw_lb": None,
                    "diameter_cm": float(diam_cm),
                    "width_cm": float(width_cm),
                    "received_date": received,
                    "trailer": "",
                    "lot": lot,
                    "order": order,
                    "qty_rolls": int(qty),
                    "weight_kg_per_roll": float(weight_kg_per_roll),
                    "weight_total": float(weight_total),
                    "weight_unit": "kg",
                }
            )

    return records
