from __future__ import annotations
from dataclasses import dataclass
from datetime import date
from typing import List, Optional, Literal, Dict

Orientation = Literal["standing"]

@dataclass(frozen=True)
class EquipmentProfile:
    name: str
    internal_length_ft: float
    internal_width_ft: float
    internal_height_ft: float
    max_payload_kg: int
    door_width_ft: Optional[float] = None
    door_height_ft: Optional[float] = None
    orientation_allowed: Orientation = "standing"

    @property
    def equipment_type(self) -> str:
        return self.name

    @property
    def internal_length_m(self) -> float:
        return self.internal_length_ft * 0.3048

    @property
    def internal_width_m(self) -> float:
        return self.internal_width_ft * 0.3048

    @property
    def internal_height_m(self) -> float:
        return self.internal_height_ft * 0.3048

    @property
    def door_width_m(self) -> float:
        return (self.door_width_ft or self.internal_width_ft) * 0.3048

    @property
    def door_height_m(self) -> float:
        return (self.door_height_ft or self.internal_height_ft) * 0.3048

@dataclass(frozen=True)
class RollItem:
    roll_id: str
    diameter_cm: float
    width_cm: float
    weight_kg: int
    received_date: date
    qty: int = 1
    stackable: bool = False
    max_stack: int = 1
    handling_notes: Optional[str] = None

@dataclass
class PlacedRoll:
    roll_id: str
    row: int                 # 1..N (nose -> doors)
    lane: str                # "L" "C" "R" or numbered lanes for wide equipment
    level: int               # 1=on floor, 2=stacked, ...
    diameter_cm: float
    width_cm: float
    weight_kg: int
    x_m: float = 0.0
    y_m: float = 0.0
    footprint_length_m: float = 0.0
    footprint_width_m: float = 0.0
    height_m: float = 0.0

@dataclass
class LoadingPlan:
    equipment: EquipmentProfile
    placed: List[PlacedRoll]
    total_weight_kg: int
    payload_utilization_pct: float
    space_utilization_pct: float
    floor_utilization_pct: float
    weight_balance: Dict[str, float]
    safety_checks: List[str]
    notes: List[str]
    fifo_skips: List[str]
    remaining_inventory: Dict[str, int]  # roll_id -> remaining qty
