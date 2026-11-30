"""Data models shared by the BOM parser, Mouser matcher and Excel writer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


MatchStatus = Literal["verified", "unresolved", "excluded"]


@dataclass(slots=True)
class RawBomRow:
    excel_row: int
    quantity: int
    designators: str = ""
    comment: str = ""
    description: str = ""
    footprint: str = ""
    library_reference: str = ""
    manufacturer_part_number: str = ""


@dataclass(slots=True)
class QuantityDetection:
    basis: Literal["per_board", "production_total"] | None
    multiplier: int | None
    explanation: str


@dataclass(slots=True)
class ParsedSpec:
    component_type: str = "other"
    value: str = ""
    value_kind: str = ""
    value_base: float | None = None
    footprint: str = ""
    tolerance_percent: float | None = None
    precision: str = ""
    voltage_v: float | None = None
    power_w: float | None = None
    current_a: float | None = None
    dielectric: str = ""
    frequency_hz: float | None = None
    load_capacitance_f: float | None = None
    pitch_mm: float | None = None
    pin_count: int | None = None
    color: str = ""
    orientation: str = ""


@dataclass(slots=True)
class PriceBreak:
    quantity: int
    unit_price: float
    currency: str = "EUR"


@dataclass(slots=True)
class MouserProduct:
    mouser_part_number: str
    manufacturer_part_number: str
    manufacturer: str
    description: str
    category: str
    stock: int
    minimum_order_quantity: int
    order_multiple: int
    lifecycle_status: str
    product_url: str
    attributes: dict[str, str] = field(default_factory=dict)
    price_breaks: list[PriceBreak] = field(default_factory=list)


@dataclass(slots=True)
class CandidateSuggestion:
    manufacturer_part_number: str
    mouser_part_number: str
    manufacturer: str
    stock: int
    product_url: str
    reason: str = ""


@dataclass(slots=True)
class Component:
    component_type: str
    designators: str
    quantity_per_pcb: int
    boards: int
    extra: int
    requested_quantity: int
    value: str = ""
    value_kind: str = ""
    value_base: float | None = None
    footprint: str = ""
    tolerance_percent: float | None = None
    precision: str = ""
    voltage_v: float | None = None
    voltage_is_default: bool = False
    power_w: float | None = None
    power_is_default: bool = False
    current_a: float | None = None
    dielectric: str = ""
    frequency_hz: float | None = None
    load_capacitance_f: float | None = None
    pitch_mm: float | None = None
    pin_count: int | None = None
    color: str = ""
    orientation: str = ""
    source_mpn: str = ""
    identifier_hints: list[str] = field(default_factory=list)
    original_comment: str = ""
    original_description: str = ""
    original_footprint: str = ""
    original_library_reference: str = ""
    source_rows: list[int] = field(default_factory=list)
    status: MatchStatus = "unresolved"
    reason: str = ""
    warnings: list[str] = field(default_factory=list)
    match_confidence: str = ""
    selected: MouserProduct | None = None
    order_quantity: int = 0
    suggestions: list[CandidateSuggestion] = field(default_factory=list)

    @property
    def source_rows_text(self) -> str:
        return ", ".join(str(row) for row in self.source_rows)

    @property
    def display_name(self) -> str:
        return self.source_mpn or self.value or self.original_comment or self.designators

