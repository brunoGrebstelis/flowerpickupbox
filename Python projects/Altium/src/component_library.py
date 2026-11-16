"""User-approved component mappings for ambiguous Altium BOM entries."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from models import Component, MouserProduct


LIBRARY_PATH = Path(__file__).with_name("component_library.json")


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
        component.selected = MouserProduct(
            mouser_part_number=str(product_data.get("mouser_part_number", "")),
            manufacturer_part_number=str(product_data.get("manufacturer_part_number", "")),
            manufacturer=str(product_data.get("manufacturer", "Local library")),
            description=str(product_data.get("description", entry.get("name", ""))),
            category="User-approved local component library",
            stock=0,
            minimum_order_quantity=1,
            order_multiple=1,
            lifecycle_status="",
            product_url=str(product_data.get("product_url", "")),
            attributes={"Local Library": "true"},
        )
        component.status = "verified"
        component.reason = ""
        component.match_confidence = "User-approved local component library mapping"
        component.warnings.append(
            "Local library mapping: Mouser part number approved by the user; check live stock on Mouser."
        )
        return True
    return False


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
