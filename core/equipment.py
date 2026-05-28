from __future__ import annotations

from .models import EquipmentProfile

LB_TO_KG = 0.45359237


CONTAINER_40FT = EquipmentProfile(
    name="40FT_CONTAINER",
    internal_length_ft=40,
    internal_width_ft=8,
    internal_height_ft=8,
    max_payload_kg=26000,
)

CONTAINER_53FT = EquipmentProfile(
    name="53FT_TRAILER",
    internal_length_ft=53,
    internal_width_ft=8,
    internal_height_ft=8,
    max_payload_kg=int(round(42500 * LB_TO_KG)),
)

WAGON_50FT = EquipmentProfile(
    name="50FT_WAGON",
    internal_length_ft=50,
    internal_width_ft=10,
    internal_height_ft=10,
    max_payload_kg=int(round(210000 * LB_TO_KG)),
)

EQUIPMENT_PROFILES = {
    CONTAINER_40FT.name: CONTAINER_40FT,
    CONTAINER_53FT.name: CONTAINER_53FT,
    WAGON_50FT.name: WAGON_50FT,
}
