"""User-approved component mappings for ambiguous Altium BOM entries."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

from models import Component, MouserProduct, RawBomRow


LIBRARY_PATH = Path(__file__).with_name("component_library.json")


def apply_source_library_overrides(
    rows: Sequence[RawBomRow],
    source_file: Path,
) -> tuple[list[RawBomRow], list[str]]:
    """Apply narrowly scoped, user-approved corrections to deficient exports.

    Some Altium exports contain only generic library comments such as R0402 or
    C0603 even though the schematic has a value.  These corrections are keyed
    by both the source filename and the complete designator set so they cannot
    silently leak into another project.
    """
    result = list(rows)
    warnings: list[str] = []
    source_stem = _normalize(source_file.stem)
    allowed_fields = {
        "comment",
        "description",
        "footprint",
        "library_reference",
        "manufacturer_part_number",
    }
    for entry in _load_library():
        override = entry.get("source_override")
        if not isinstance(override, dict) or not _source_is_approved(entry, source_stem):
            continue
        wanted_designators = _designator_set(override.get("designators", []))
        if not wanted_designators:
            continue
        for index, row in enumerate(result):
            if _designator_set(row.designators) != wanted_designators:
                continue
            changes = {
                field: str(override[field])
                for field in allowed_fields
                if field in override and override[field] is not None
            }
            if not changes:
                continue
            result[index] = replace(row, **changes)
            warnings.append(
                f"Row {row.excel_row}: applied approved project correction "
                f"{entry.get('name', 'from local component library')}."
            )
    return result, warnings


@lru_cache(maxsize=1)
def _load_library() -> tuple[dict[str, Any], ...]:
    try:
        document = json.loads(LIBRARY_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Could not load local component library {LIBRARY_PATH}: {exc}") from exc
    if not isinstance(document, list):
        raise RuntimeError("The local component library must contain a JSON list.")
    return tuple(entry for entry in document if isinstance(entry, dict))


def apply_local_library(component: Component) -> bool:
    """Resolve a component from an explicitly approved local mapping."""
    for entry in _load_library():
        if not _matches(component, entry.get("match", {})):
            continue
        product_data = entry.get("product", {})
        if not isinstance(product_data, dict) or not product_data.get("mouser_part_number"):
            continue
        component.selected = _local_product(product_data, str(entry.get("name", "")))
        component.status = "verified"
        component.reason = ""
        component.match_confidence = "User-approved local component library mapping"
        component.warnings.append(
            "Local library mapping: Mouser part number approved by the user; check live stock on Mouser."
        )
        return True
    return False


def expand_project_library_components(
    components: Sequence[Component],
    source_file: Path,
) -> list[Component]:
    """Expand approved project-specific entries that require multiple order lines."""
    expanded: list[Component] = []
    source_stem = _normalize(source_file.stem)
    for component in components:
        forced = next(
            (
                entry for entry in _load_library()
                if entry.get("force_unresolved_reason")
                and _source_is_approved(entry, source_stem)
                and _matches(component, entry.get("match", {}))
            ),
            None,
        )
        if forced is not None:
            component.status = "unresolved"
            component.reason = str(forced["force_unresolved_reason"]).strip()
            component.selected = None
            component.match_confidence = ""
            expanded.append(component)
            continue

        expansion = next(
            (
                entry for entry in _load_library()
                if isinstance(entry.get("products"), list)
                and _matches(component, entry.get("match", {}))
            ),
            None,
        )
        if expansion is None:
            expanded.append(component)
            continue

        if not _source_is_approved(expansion, source_stem):
            component.status = "unresolved"
            component.reason = str(expansion.get("fallback_reason", "")).strip() or (
                "This component requires multiple project-specific order lines."
            )
            expanded.append(component)
            continue

        for product_data in expansion["products"]:
            if not isinstance(product_data, dict) or not product_data.get("mouser_part_number"):
                continue
            label = str(product_data.get("label", "contact")).strip()
            clone = replace(
                component,
                component_type="battery contact",
                designators=f"{component.designators} [{label}]",
                source_mpn=str(product_data.get("manufacturer_part_number", "")),
                identifier_hints=[str(product_data.get("manufacturer_part_number", ""))],
                source_rows=list(component.source_rows),
                status="verified",
                reason="",
                warnings=[
                    *component.warnings,
                    "STx button project rule: CR2430 footprint expanded into separate positive and negative contacts.",
                    "Local library mapping: check live Mouser stock before ordering.",
                ],
                match_confidence="User-approved STx button multi-part library mapping",
                selected=_local_product(product_data, str(expansion.get("name", ""))),
                order_quantity=component.requested_quantity,
                suggestions=[],
            )
            expanded.append(clone)
    return expanded


def _source_is_approved(entry: dict[str, Any], normalized_source_stem: str) -> bool:
    approved_stems = {
        _normalize(str(value))
        for value in entry.get("approved_source_stems", [])
        if str(value).strip()
    }
    return bool(approved_stems) and normalized_source_stem in approved_stems


def _designator_set(value: object) -> set[str]:
    if isinstance(value, (list, tuple, set)):
        text = " ".join(str(item) for item in value)
    else:
        text = str(value or "")
    return {
        token.upper()
        for token in re.findall(r"[A-Za-z]+\d+", text)
    }


def _local_product(product_data: dict[str, Any], fallback_description: str) -> MouserProduct:
    return MouserProduct(
        mouser_part_number=str(product_data.get("mouser_part_number", "")),
        manufacturer_part_number=str(product_data.get("manufacturer_part_number", "")),
        manufacturer=str(product_data.get("manufacturer", "Local library")),
        description=str(product_data.get("description", fallback_description)),
        category="User-approved local component library",
        stock=0,
        minimum_order_quantity=1,
        order_multiple=1,
        lifecycle_status="",
        product_url=str(product_data.get("product_url", "")),
        attributes={"Local Library": "true"},
    )


def _matches(component: Component, rule: object) -> bool:
    if not isinstance(rule, dict) or not rule:
        return False
    designator = str(rule.get("designator", "")).strip().casefold()
    if designator:
        designators = {
            token.casefold()
            for token in re.findall(r"[A-Za-z]+\d+", component.designators)
        }
        if designator not in designators:
            return False
    footprint = str(rule.get("footprint", "")).strip()
    if footprint and _normalize(footprint) not in {
        _normalize(component.footprint),
        _normalize(component.original_footprint),
    }:
        return False
    identifier = str(rule.get("identifier", "")).strip()
    if identifier:
        identifiers = {
            _normalize(value)
            for value in (
                component.source_mpn,
                component.original_comment,
                component.original_footprint,
                component.original_library_reference,
                *component.identifier_hints,
            )
            if value
        }
        if _normalize(identifier) not in identifiers:
            return False
    return True


def _normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())
