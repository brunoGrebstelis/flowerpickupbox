"""Normalize supplier pricing and availability for comparison reports."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Sequence

from models import Component, MouserProduct


@dataclass(slots=True)
class SupplierOffer:
    supplier: str
    manufacturer_part_number: str
    supplier_part_number: str
    requested_quantity: int
    order_quantity: int
    stock: int | None = None
    future_availability: str = ""
    unit_price: float | None = None
    total_price: float | None = None
    currency: str = "EUR"
    minimum_order_quantity: int = 1
    order_multiple: int = 1
    availability: str = "Unknown"
    status: str = ""
    product_url: str = ""


@dataclass(slots=True)
class ComparisonLine:
    component: Component
    manufacturer_part_number: str
    mouser: SupplierOffer | None
    wurth: SupplierOffer | None
    recommendation: str


def build_comparison_lines(
    components: Sequence[Component],
    wurth_api_status: str,
) -> list[ComparisonLine]:
    lines: list[ComparisonLine] = []
    for component in components:
        if component.status == "excluded":
            continue
        product = component.selected
        mpn = (
            product.manufacturer_part_number if product
            else component.source_mpn or (component.identifier_hints[0] if component.identifier_hints else "")
        )
        mouser = _mouser_offer(component, product) if product else None
        wurth = _wurth_placeholder(component, mpn, product, wurth_api_status)
        lines.append(ComparisonLine(
            component=component,
            manufacturer_part_number=mpn,
            mouser=mouser,
            wurth=wurth,
            recommendation=_recommend(mouser, wurth),
        ))
    return lines


def _mouser_offer(component: Component, product: MouserProduct) -> SupplierOffer:
    order_quantity = _rounded_order_quantity(
        component.order_quantity,
        product.minimum_order_quantity,
        product.order_multiple,
    )
    unit_price, currency = _price_at_quantity(product, order_quantity)
    stock = None if product.attributes.get("Local Library") == "true" else product.stock
    return SupplierOffer(
        supplier="Mouser",
        manufacturer_part_number=product.manufacturer_part_number,
        supplier_part_number=product.mouser_part_number,
        requested_quantity=component.order_quantity,
        order_quantity=order_quantity,
        stock=stock,
        unit_price=unit_price,
        total_price=unit_price * order_quantity if unit_price is not None else None,
        currency=currency,
        minimum_order_quantity=product.minimum_order_quantity,
        order_multiple=product.order_multiple,
        availability=_availability(stock, order_quantity),
        status="Exact Mouser match" if component.status == "verified" else component.reason,
        product_url=product.product_url,
    )


def _wurth_placeholder(
    component: Component,
    mpn: str,
    product: MouserProduct | None,
    api_status: str,
) -> SupplierOffer | None:
    manufacturer = product.manufacturer if product else ""
    is_wurth = "wurth" in _ascii(manufacturer) or bool(re.fullmatch(r"\d{12}", mpn))
    if not is_wurth:
        return None
    return SupplierOffer(
        supplier="Wurth Elektronik",
        manufacturer_part_number=mpn,
        supplier_part_number=mpn,
        requested_quantity=component.requested_quantity,
        order_quantity=component.requested_quantity,
        availability="API not configured",
        status=api_status,
        product_url="",
    )


def _price_at_quantity(product: MouserProduct, quantity: int) -> tuple[float | None, str]:
    eligible = [price for price in product.price_breaks if price.quantity <= quantity]
    if not eligible:
        return None, "EUR"
    selected = max(eligible, key=lambda price: price.quantity)
    return selected.unit_price, selected.currency


def _rounded_order_quantity(requested: int, minimum: int, multiple: int) -> int:
    minimum = max(minimum, 1)
    multiple = max(multiple, 1)
    return max(minimum, math.ceil(requested / multiple) * multiple)


def _availability(stock: int | None, quantity: int) -> str:
    if stock is None:
        return "Stock not checked"
    if stock >= quantity:
        return "Ready for full dispatch"
    if stock > 0:
        return f"Partial stock ({stock}/{quantity})"
    return "Unavailable / lead time"


def _recommend(mouser: SupplierOffer | None, wurth: SupplierOffer | None) -> str:
    ready = [
        offer for offer in (mouser, wurth)
        if offer and offer.availability == "Ready for full dispatch"
    ]
    priced = [offer for offer in ready if offer.total_price is not None]
    if priced:
        return min(priced, key=lambda offer: offer.total_price or math.inf).supplier
    if ready:
        return ready[0].supplier + " (price unavailable)"
    return "No supplier can currently confirm full dispatch"


def _ascii(value: str) -> str:
    return value.casefold().replace("\u00fc", "u")
