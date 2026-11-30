"""Turn inconsistent BOM text into conservative, comparable component specifications."""

from __future__ import annotations

import math
import re
from collections import OrderedDict
from dataclasses import replace
from typing import Iterable, Sequence

from models import Component, ParsedSpec, RawBomRow


DNP_MARKERS = {
    "nc", "nm", "dnp", "dni", "not fitted", "not mounted", "do not fit",
    "do not populate", "testpoint", "fiducial",
}

STANDARD_PACKAGES = {
    "01005", "0201", "0402", "0603", "0805", "1206", "1210", "1812",
    "2010", "2512",
}


def parse_and_group_components(
    rows: Sequence[RawBomRow],
    boards: int,
    passive_extra: int,
) -> list[Component]:
    parsed = [_component_from_row(row, boards, passive_extra) for row in rows]
    grouped: OrderedDict[tuple[object, ...], Component] = OrderedDict()
    for component in parsed:
        key = _grouping_key(component)
        if key not in grouped:
            grouped[key] = component
            continue
        _merge_component(grouped[key], component, boards, passive_extra)
    return list(grouped.values())


def parse_spec_text(text: str, kind_hint: str = "") -> ParsedSpec:
    normalized = normalize_units(text)
    component_type = kind_hint or detect_component_type("", normalized)
    value_kind, value_base, value = _primary_value(component_type, normalized)
    tolerance_match = re.search(r"(?:±|\+/-)?\s*(\d+(?:\.\d+)?)\s*%", normalized)
    tolerance = float(tolerance_match.group(1)) if tolerance_match else None
    ppm_match = re.search(r"(?:±|\+/-)?\s*(\d+(?:\.\d+)?)\s*ppm\b", normalized, re.I)
    precision = ""
    if tolerance is not None:
        precision = f"{_format_number(tolerance)}%"
    elif ppm_match:
        precision = f"{_format_number(float(ppm_match.group(1)))}ppm"
    voltage_values = _scaled_values(normalized, r"(?<![\w.])(\d+(?:\.\d+)?)\s*(k?V)(?:DC|AC)?\b", {"v": 1, "kv": 1000})
    power_values = _power_values(normalized)
    current_values = _scaled_values(normalized, r"(?<![\w.])(\d+(?:\.\d+)?)\s*(m?A)\b", {"a": 1, "ma": 1e-3})
    dielectric_match = re.search(r"\b(C0G|COG|NP0|NPO|X7R|X5R|Y5V|X7S|X6S)\b", normalized, re.I)
    dielectric = ""
    if dielectric_match:
        dielectric = dielectric_match.group(1).upper().replace("COG", "C0G").replace("NPO", "NP0")
    pin_match = re.search(r"\b(\d{1,3})\s*(?:pin|pins|position|positions|contact|contacts|pads)\b", normalized, re.I)
    pitch_match = re.search(r"\bpitch\s*(\d+(?:\.\d+)?)\s*mm\b|\b(\d+(?:\.\d+)?)\s*mm\s*pitch\b", normalized, re.I)
    color_match = re.search(r"\b(red|green|blue|yellow|amber|orange|white|violet|purple|cyan)\b", normalized, re.I)
    orientation = ""
    if re.search(r"\b(?:side view|right angle)\b", normalized, re.I):
        orientation = "side view"
    elif re.search(r"\bvertical\b", normalized, re.I):
        orientation = "vertical"
    elif re.search(r"\bhorizontal\b", normalized, re.I):
        orientation = "horizontal"
    load_cap = None
    if component_type == "crystal":
        cap_values = _extract_kind_values("capacitor", normalized)
        load_cap = cap_values[0] if cap_values else None
    return ParsedSpec(
        component_type=component_type,
        value=value,
        value_kind=value_kind,
        value_base=value_base,
        footprint=normalize_footprint(normalized),
        tolerance_percent=tolerance,
        precision=precision,
        voltage_v=max(voltage_values) if voltage_values else None,
        power_w=max(power_values) if power_values else None,
        current_a=max(current_values) if current_values else None,
        dielectric=dielectric,
        frequency_hz=value_base if value_kind == "frequency" else None,
        load_capacitance_f=load_cap,
        pitch_mm=float(next(value for value in pitch_match.groups() if value)) if pitch_match else None,
        pin_count=int(pin_match.group(1)) if pin_match else None,
        color=color_match.group(1).casefold() if color_match else "",
        orientation=orientation,
    )


def detect_component_type(designators: str, text: str) -> str:
    prefixes = [match.group(1).upper() for match in re.finditer(r"\b([A-Za-z]+)\d+\b", designators)]
    prefix = prefixes[0] if prefixes else ""
    if prefix == "C":
        return "capacitor"
    if prefix == "R":
        return "resistor"
    if prefix == "RN":
        return "resistor array"
    if prefix in {"L", "FB"}:
        return "inductor" if prefix == "L" else "ferrite bead"
    if prefix == "Y":
        return "crystal"
    if prefix == "Q":
        return "transistor"
    if prefix == "U":
        return "integrated circuit"
    if prefix in {"J", "P", "CN"}:
        return "connector"
    if re.search(r"\braspberry\s*pi\b", text, re.I):
        return "module"
    if prefix == "D":
        return "led" if re.search(r"\b(?:LED|mono-?color|waterclear)\b", text, re.I) else "diode"
    if prefix in {"MP", "H"}:
        return "mechanical"
    if prefix == "TP":
        return "test point"
    lowered = text.casefold()
    patterns = (
        ("resistor array", r"\b(?:resistor network|resistor array)\b"),
        ("resistor", r"\b(?:resistor|resistance|ohm|res)\b"),
        ("capacitor", r"\b(?:capacitor|capacitance|mlcc)\b"),
        ("inductor", r"\b(?:inductor|inductance|choke)\b"),
        ("led", r"\b(?:led|light emitting diode)\b"),
        ("diode", r"\b(?:diode|tvs)\b"),
        ("transistor", r"\b(?:mosfet|transistor|gan fet|bjt|igbt)\b"),
        ("crystal", r"\b(?:crystal|oscillator|resonator)\b"),
        ("connector", r"\b(?:connector|header|receptacle|socket|plug)\b"),
        ("integrated circuit", r"\b(?:controller|regulator|module|microcontroller|converter|driver|switch chip)\b"),
    )
    return next((kind for kind, pattern in patterns if re.search(pattern, lowered, re.I)), "other")


def normalize_units(text: str) -> str:
    normalized = (
        re.sub(r"(?<=\d),(?=\d)", ".", text)
        .replace("μ", "u")
        .replace("µ", "u")
        .replace("Ω", "ohm")
        .replace("Ω", "ohm")
    )
    return re.sub(r"(?<!\d)\.(\d+)", r"0.\1", normalized)


def normalize_footprint(text: str) -> str:
    metric = {
        "1005": "0402", "1608": "0603", "2012": "0805", "3216": "1206",
        "3225": "1210", "4532": "1812", "5025": "2010", "6432": "2512",
    }
    ipc_passive = re.search(
        r"\b(?:RESC|CAPC|INDC|LEDC|BEADC)?(1005|1608|2012|3216|3225|4532|5025|6432)X\d+",
        text,
        re.I,
    )
    if ipc_passive:
        return metric[ipc_passive.group(1)]
    delimited = re.search(
        r"(?:^|[_\s-])(01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)(?:$|[_\s-])",
        text,
        re.I,
    )
    if delimited:
        return delimited.group(1)
    ipc_ic = re.search(
        r"\b(UQFN|VQFN|QFN|LQFP|TQFP|TDFN|USON|SON)\d+P\d+X\d+(?:X\d+)?-(\d+)N",
        text,
        re.I,
    )
    if ipc_ic:
        return f"{ipc_ic.group(1).upper()}-{ipc_ic.group(2)}"
    package_patterns = (
        r"\b(SOT[- ]?\d+[A-Z]?(?:[- ]?\d+)?)\b",
        r"\b(SOIC[- ]?\d+)\b", r"\b(TSSOP[- ]?\d+)\b",
        r"\b(U?V?QFN[- ]?\d+)\b", r"\b(L?QFP[- ]?\d+)\b",
        r"\b(BGA[- ]?\d+)\b", r"\b(DIP[- ]?\d+)\b",
        r"\b(T?DFN[- ]?\d+)\b", r"\b(USON[- ]?\d+)\b",
        r"\b(MLP[- ]?\d+)\b", r"\b(DO[- ]?\d+[A-Z]*(?:[- ]?\d+)?)\b",
    )
    for pattern in package_patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return re.sub(r"\s+", "-", match.group(1).upper())
    return ""


def probable_part_number(value: str) -> str:
    token = value.strip()
    if not token or len(token) < 5 or len(token) > 80 or re.search(r"\s", token):
        return ""
    if "," in token and not re.fullmatch(
        r"[A-Za-z0-9#_./+()-]+,[A-Za-z0-9#_./+()-]+", token
    ):
        return ""
    if token.casefold() in DNP_MARKERS:
        return ""
    if normalize_footprint(token) in STANDARD_PACKAGES:
        return ""
    if re.fullmatch(
        r"(?:R|C|L|FB|RES|CAP|IND|BEAD)[_-]?(?:01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)",
        token,
        re.I,
    ):
        return ""
    if re.fullmatch(r"(?:CAP|RES|LED|IND|HDR)[_-].+", token, re.I):
        return ""
    if re.fullmatch(r"RASPBERRY[_ -]?PI(?:[_ -]?\d+)?", token, re.I):
        return ""
    if not re.fullmatch(r"[A-Za-z0-9#_./+(),-]+", token):
        return ""
    if sum(character.isdigit() for character in token) >= 8:
        return token
    simple_value = re.fullmatch(
        r"\d+(?:\.\d+)?(?:[pnumkMG]|meg)?(?:F|H|Hz|R|ohm)?",
        normalize_units(token),
        re.I,
    )
    if simple_value or not re.search(r"\d", token):
        return ""
    if not re.search(r"[A-Za-z]", token) and "-" not in token:
        return ""
    return token


def is_standardized_footprint(value: str) -> bool:
    if value in STANDARD_PACKAGES:
        return True
    return bool(re.fullmatch(r"(?:SOT|SOIC|TSSOP|U?V?QFN|L?QFP|BGA|DIP|T?DFN|USON|MLP|DO)-?\w+(?:-\w+)?", value, re.I))


def values_equal(left: float | None, right: float | None) -> bool:
    return left is not None and right is not None and math.isclose(
        left, right, rel_tol=1e-6, abs_tol=1e-15
    )


def _component_from_row(row: RawBomRow, boards: int, passive_extra: int) -> Component:
    all_text = " ".join(
        value for value in (row.comment, row.description, row.footprint, row.library_reference) if value
    )
    component_type = detect_component_type(row.designators, all_text)
    combined = parse_spec_text(all_text, component_type)
    footprint = normalize_footprint(row.footprint) or combined.footprint or row.footprint
    hints = _identifier_hints(row, footprint)
    extra = passive_extra if component_type in {"resistor", "capacitor"} else 0
    requested = row.quantity * boards + extra
    component = Component(
        component_type=component_type,
        designators=row.designators,
        quantity_per_pcb=row.quantity,
        boards=boards,
        extra=extra,
        requested_quantity=requested,
        order_quantity=requested,
        value=combined.value,
        value_kind=combined.value_kind,
        value_base=combined.value_base,
        footprint=footprint,
        tolerance_percent=combined.tolerance_percent,
        precision=combined.precision,
        voltage_v=combined.voltage_v,
        power_w=combined.power_w,
        current_a=combined.current_a,
        dielectric=combined.dielectric,
        frequency_hz=combined.frequency_hz,
        load_capacitance_f=combined.load_capacitance_f,
        pitch_mm=combined.pitch_mm,
        pin_count=combined.pin_count,
        color=combined.color,
        orientation=combined.orientation,
        source_mpn=row.manufacturer_part_number,
        identifier_hints=hints,
        original_comment=row.comment,
        original_description=row.description,
        original_footprint=row.footprint,
        original_library_reference=row.library_reference,
        source_rows=[row.excel_row],
    )
    marker = " ".join(row.comment.casefold().replace("-", " ").split())
    if marker in DNP_MARKERS or component_type == "test point":
        component.status = "excluded"
        component.reason = f"Source row is marked {row.comment or component_type}."
        component.extra = 0
        component.requested_quantity = 0
        component.order_quantity = 0
        return component
    if len(hints) > 1:
        component.warnings.append(
            f"Multiple identifier hints found ({'; '.join(hints)}); using the first BOM-field match first."
        )
    conflicts = _specification_conflicts(component_type, row.comment, row.description)
    if conflicts:
        component.warnings.extend(
            f"{conflict} Used the first BOM field (Comment) as requested."
            for conflict in conflicts
        )
    _apply_common_defaults(component)
    if not component.value and component_type in {"resistor", "capacitor", "inductor", "crystal"}:
        component.warnings.append("Electrical value could not be parsed.")
    if not component.footprint:
        component.warnings.append("Footprint could not be parsed.")
    return component


def _identifier_hints(row: RawBomRow, normalized_footprint: str) -> list[str]:
    hints: list[str] = []
    for value in (
        row.manufacturer_part_number,
        row.comment,
        row.library_reference,
        row.footprint if re.fullmatch(r"\d{8,}[A-Za-z0-9-]*", row.footprint.strip()) else "",
    ):
        hint = probable_part_number(value)
        if hint and hint.casefold() not in {existing.casefold() for existing in hints}:
            hints.append(hint)
    for hint in _embedded_part_numbers(row.description):
        if hint.casefold() not in {existing.casefold() for existing in hints}:
            hints.append(hint)
    return hints


def _embedded_part_numbers(text: str) -> list[str]:
    """Recover long catalogue numbers buried inside an Altium description."""
    hints: list[str] = []
    for token in re.findall(r"[A-Za-z0-9#_./+()-]{5,}", text):
        if sum(character.isdigit() for character in token) < 6:
            continue
        hint = probable_part_number(token.strip("()."))
        if hint:
            hints.append(hint)
    return list(dict.fromkeys(hints))


def _apply_common_defaults(component: Component) -> None:
    """Apply conventional ratings only when the BOM is silent.

    These are selection defaults, not claims about the original design, so every
    choice is recorded in the workbook.
    """
    if (
        component.component_type == "capacitor"
        and component.value_base is not None
        and component.voltage_v is None
    ):
        component.voltage_v = _common_capacitor_voltage(
            component.value_base, component.footprint
        )
        component.voltage_is_default = True
        component.warnings.append(
            f"BOM voltage missing; used common {component.voltage_v:g}V selection default."
        )

    if (
        component.component_type == "resistor"
        and component.value_base is not None
        and 0 < component.value_base < 1
        and component.power_w is None
    ):
        common_power = {
            "0201": 0.05,
            "0402": 0.063,
            "0603": 0.1,
            "0805": 0.125,
            "1206": 0.25,
            "2010": 0.75,
            "2512": 1.0,
        }.get(component.footprint, 0.1)
        component.power_w = common_power
        component.power_is_default = True
        component.warnings.append(
            f"BOM power missing; used common {common_power:g}W rating for {component.footprint or 'this package'}."
        )


def _common_capacitor_voltage(value_f: float, footprint: str) -> float:
    """Choose a practical common MLCC voltage when the BOM gives no rating."""
    package = footprint.casefold()
    if value_f <= 100.001e-9:
        return 50.0
    if value_f <= 1.000001e-6:
        return {"0201": 10.0, "0402": 16.0, "0603": 25.0}.get(package, 25.0)
    if value_f <= 4.700001e-6:
        return {"0201": 6.3, "0402": 6.3, "0603": 16.0, "0805": 25.0}.get(
            package, 16.0
        )
    if value_f <= 10.000001e-6:
        return {"0201": 4.0, "0402": 6.3, "0603": 10.0, "0805": 16.0}.get(
            package, 10.0
        )
    return {"0201": 4.0, "0402": 4.0, "0603": 6.3, "0805": 10.0}.get(
        package, 10.0
    )


def _specification_conflicts(kind: str, comment: str, description: str) -> list[str]:
    if kind not in {"resistor", "capacitor", "inductor", "crystal"}:
        return []
    found: list[tuple[str, float]] = []
    for label, text in (("Comment", comment), ("Description", description)):
        for value in _extract_kind_values(kind, normalize_units(text)):
            if not any(values_equal(value, existing) for _, existing in found):
                found.append((label, value))
    if len(found) <= 1:
        return []
    details = ", ".join(f"{label}={_format_engineering(value, kind)}" for label, value in found)
    return [f"Conflicting electrical values in source fields ({details})."]


def _primary_value(kind: str, text: str) -> tuple[str, float | None, str]:
    values = _extract_kind_values(kind, text)
    if not values:
        return _value_kind(kind), None, ""
    value = values[0]
    return _value_kind(kind), value, _format_engineering(value, kind)


def _extract_kind_values(kind: str, text: str) -> list[float]:
    values: list[float] = []
    if kind == "resistor":
        for match in re.finditer(r"(?<![\w.])(\d+(?:\.\d+)?|\.\d+)\s*([mMkKMG]?)\s*(?:ohm|ohms)\b", text, re.I):
            prefix = match.group(2)
            factor = 1e-3 if prefix == "m" else 1e3 if prefix.casefold() == "k" else 1e6 if prefix == "M" else 1e9 if prefix.casefold() == "g" else 1
            values.append(float(match.group(1)) * factor)
        for match in re.finditer(r"\b(\d+(?:\.\d+)?)\s*([mM]?)R\b", text):
            factor = 1e-3 if match.group(2) == "m" else 1e6 if match.group(2) == "M" else 1
            values.append(float(match.group(1)) * factor)
        for match in re.finditer(r"\b(\d+)([RrKkMm])(\d+)\b", text):
            prefix = match.group(2)
            factor = 1 if prefix.casefold() == "r" else 1e3 if prefix.casefold() == "k" else 1e6
            values.append(float(f"{match.group(1)}.{match.group(3)}") * factor)
        for match in re.finditer(r"\b(\d+(?:\.\d+)?)\s*([kKmMG])\b", text):
            prefix = match.group(2)
            factor = 1e3 if prefix.casefold() == "k" else 1e6 if prefix == "M" else 1e9
            values.append(float(match.group(1)) * factor)
        if re.search(r"(?<![\d.])0(?:R|\s*ohm)?(?![\d.])|\bzero ohm\b", text, re.I):
            values.append(0.0)
    elif kind in {"capacitor", "inductor"}:
        unit = "F" if kind == "capacitor" else "H"
        factors = {"": 1, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}
        for match in re.finditer(rf"(?<!\w)(\d+(?:\.\d+)?|\.\d+)\s*([pnum]?)\s*{unit}\b", text, re.I):
            values.append(float(match.group(1)) * factors[match.group(2).casefold()])
    elif kind == "crystal":
        factors = {"": 1, "k": 1e3, "m": 1e6, "g": 1e9}
        for match in re.finditer(r"(?<!\w)(\d+(?:\.\d+)?)\s*([kMG]?)\s*Hz\b", text, re.I):
            values.append(float(match.group(1)) * factors[match.group(2).casefold()])
    return _unique_floats(values)


def _power_values(text: str) -> list[float]:
    values: list[float] = []
    for match in re.finditer(r"\b(\d+)\s*/\s*(\d+)\s*W\b", text, re.I):
        if int(match.group(2)):
            values.append(int(match.group(1)) / int(match.group(2)))
    values.extend(_scaled_values(text, r"(\d+(?:\.\d+)?)\s*(m?W)\b", {"w": 1, "mw": 1e-3}))
    values.extend(
        float(match.group(1))
        for match in re.finditer(r"\b(\d+(?:\.\d+)?)\s*watts?\b", text, re.I)
    )
    return _unique_floats(values)


def _scaled_values(text: str, pattern: str, factors: dict[str, float]) -> list[float]:
    return [
        float(match.group(1)) * factors[match.group(2).casefold()]
        for match in re.finditer(pattern, text, re.I)
    ]


def _unique_floats(values: Iterable[float]) -> list[float]:
    unique: list[float] = []
    for value in values:
        if not any(math.isclose(value, existing, rel_tol=1e-6, abs_tol=1e-15) for existing in unique):
            unique.append(value)
    return unique


def _value_kind(kind: str) -> str:
    return {
        "resistor": "resistance",
        "capacitor": "capacitance",
        "inductor": "inductance",
        "crystal": "frequency",
    }.get(kind, "")


def _format_engineering(value: float, kind: str) -> str:
    units = {
        "resistor": ("ohm", ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1, ""), (1e-3, "m"))),
        "capacitor": ("F", ((1, ""), (1e-3, "m"), (1e-6, "u"), (1e-9, "n"), (1e-12, "p"))),
        "inductor": ("H", ((1, ""), (1e-3, "m"), (1e-6, "u"), (1e-9, "n"))),
        "crystal": ("Hz", ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1, ""))),
    }
    if kind not in units:
        return _format_number(value)
    unit, scales = units[kind]
    if value == 0:
        return f"0{unit}"
    for scale, prefix in scales:
        scaled = value / scale
        if 1 <= abs(scaled) < 1000:
            return f"{_format_number(scaled)}{prefix}{unit}"
    return f"{value:g}{unit}"


def _format_number(value: float) -> str:
    return f"{value:g}"


def _grouping_key(component: Component) -> tuple[object, ...]:
    if component.status == "excluded" or component.reason:
        return ("row", component.source_rows[0])
    if component.component_type in {"resistor", "capacitor"}:
        return (
            component.component_type,
            component.value_kind,
            _rounded(component.value_base),
            component.footprint.casefold(),
            component.tolerance_percent,
            component.voltage_v,
            component.power_w,
            component.dielectric,
        )
    if component.source_mpn:
        return ("mpn", _normalize_identifier(component.source_mpn))
    if component.identifier_hints:
        return ("hint", _normalize_identifier(component.identifier_hints[0]))
    return ("row", component.source_rows[0])


def _merge_component(target: Component, source: Component, boards: int, passive_extra: int) -> None:
    target.quantity_per_pcb += source.quantity_per_pcb
    target.designators = _merge_text_values(target.designators, source.designators)
    target.source_rows.extend(source.source_rows)
    target.identifier_hints = list(dict.fromkeys(target.identifier_hints + source.identifier_hints))
    target.original_comment = _merge_text_values(target.original_comment, source.original_comment)
    target.original_description = _merge_text_values(target.original_description, source.original_description)
    target.original_footprint = _merge_text_values(target.original_footprint, source.original_footprint)
    target.original_library_reference = _merge_text_values(
        target.original_library_reference, source.original_library_reference
    )
    target.extra = passive_extra if target.component_type in {"resistor", "capacitor"} else 0
    target.requested_quantity = target.quantity_per_pcb * boards + target.extra
    target.order_quantity = target.requested_quantity


def _merge_text_values(left: str, right: str) -> str:
    values = [value for value in (left, right) if value]
    return "; ".join(dict.fromkeys(values))


def _normalize_identifier(value: str) -> str:
    return re.sub(r"[\s_-]+", "", value).casefold()


def _rounded(value: float | None) -> float | None:
    return None if value is None else float(f"{value:.12g}")

