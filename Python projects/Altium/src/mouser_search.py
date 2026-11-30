"""Mouser Search API client and conservative automatic product resolver."""

from __future__ import annotations

import json
import math
import re
import time
from collections import deque
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlencode
from urllib.request import Request, urlopen

from component_parser import (
    is_standardized_footprint,
    normalize_footprint,
    parse_spec_text,
    values_equal,
)
from component_library import apply_local_library
from models import CandidateSuggestion, Component, MouserProduct, PriceBreak


PrintFn = Callable[[str], None]
API_ROOT = "https://api.mouser.com/api/v1"
API_TIMEOUT_SECONDS = 35
MAX_RESULTS = 50
MAX_CALLS_PER_MINUTE = 30
CACHE_TTL_SECONDS = 6 * 60 * 60
MOUSER_DE_SEARCH_ROOT = "https://www.mouser.de/c/?q="
PARAMETER_SUBSTITUTION_TYPES = {"resistor", "capacitor", "inductor"}


class MouserSearchError(RuntimeError):
    pass


class MouserSearchAuthenticationError(MouserSearchError):
    pass


class MouserSearchClient:
    def __init__(
        self,
        api_key: str,
        print_fn: PrintFn = print,
        cache_path: Path | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self._print = print_fn
        self._cache: dict[tuple[str, str, bool], list[MouserProduct]] = {}
        self._call_times: deque[float] = deque()
        self._cache_path = cache_path
        self._load_cache()

    def validate(self) -> None:
        if not self._api_key:
            raise MouserSearchAuthenticationError("A Search API key was not supplied.")
        # Always contact Mouser here; a public product cache must never make an
        # invalid credential appear valid.
        self._post(
            "/search/partnumber",
            {
                "SearchByPartRequest": {
                    "mouserPartNumber": "RC0402FR-0710KL",
                    "partSearchOptions": "Exact",
                }
            },
        )

    def search_part_number(self, part_number: str) -> list[MouserProduct]:
        key = ("part", part_number.casefold(), False)
        if key in self._cache:
            return self._cache[key]
        payload = {
            "SearchByPartRequest": {
                "mouserPartNumber": part_number,
                "partSearchOptions": "Exact",
            }
        }
        response = self._post("/search/partnumber", payload)
        products = _products_from_response(response)
        self._cache[key] = products
        self._save_cache()
        return products

    def search_keyword(self, keyword: str, in_stock_only: bool = True) -> list[MouserProduct]:
        key = ("keyword", keyword.casefold(), in_stock_only)
        if key in self._cache:
            return self._cache[key]
        payload = {
            "SearchByKeywordRequest": {
                "keyword": keyword,
                "records": MAX_RESULTS,
                "startingRecord": 0,
                "searchOptions": "InStock" if in_stock_only else "None",
                "searchWithYourSignUpLanguage": "false",
            }
        }
        response = self._post("/search/keyword", payload)
        products = _products_from_response(response)
        self._cache[key] = products
        self._save_cache()
        return products

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._wait_for_slot()
        url = f"{API_ROOT}{path}?{urlencode({'apiKey': self._api_key})}"
        request = Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=API_TIMEOUT_SECONDS) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            safe_body = body.replace(self._api_key, "[REDACTED]")
            message = f"HTTP {exc.code}: {_compact_error(safe_body)}"
            if exc.code in {401, 403} or _is_key_error(message):
                raise MouserSearchAuthenticationError(message) from None
            raise MouserSearchError(message) from None
        except URLError as exc:
            raise MouserSearchError(f"Could not connect to Mouser Search API: {exc.reason}") from None
        except TimeoutError:
            raise MouserSearchError("Mouser Search API request timed out.") from None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise MouserSearchError("Mouser returned invalid JSON.") from None
        errors = data.get("Errors") or []
        if errors:
            message = "; ".join(_api_error_text(error) for error in errors)
            if _is_key_error(message):
                raise MouserSearchAuthenticationError(message)
            raise MouserSearchError(message)
        return data

    def _wait_for_slot(self) -> None:
        now = time.monotonic()
        while self._call_times and now - self._call_times[0] >= 60:
            self._call_times.popleft()
        if len(self._call_times) >= MAX_CALLS_PER_MINUTE:
            wait_seconds = 60 - (now - self._call_times[0]) + 0.05
            if wait_seconds >= 3:
                self._print(
                    f"Mouser rate limit: waiting {math.ceil(wait_seconds)} seconds..."
                )
            time.sleep(max(wait_seconds, 0))
            now = time.monotonic()
            while self._call_times and now - self._call_times[0] >= 60:
                self._call_times.popleft()
        self._call_times.append(time.monotonic())

    def _load_cache(self) -> None:
        if self._cache_path is None or not self._cache_path.is_file():
            return
        try:
            document = json.loads(self._cache_path.read_text(encoding="utf-8"))
            now = time.time()
            for encoded_key, entry in (document.get("entries") or {}).items():
                if now - float(entry.get("saved_at", 0)) > CACHE_TTL_SECONDS:
                    continue
                raw_key = json.loads(encoded_key)
                key = (str(raw_key[0]), str(raw_key[1]), bool(raw_key[2]))
                products = []
                for item in entry.get("products", []):
                    product_data = dict(item)
                    product_data["price_breaks"] = [
                        PriceBreak(**price) for price in product_data.get("price_breaks", [])
                    ]
                    products.append(MouserProduct(**product_data))
                self._cache[key] = products
        except (OSError, ValueError, TypeError, KeyError):
            self._cache = {}

    def _save_cache(self) -> None:
        if self._cache_path is None:
            return
        entries = {
            json.dumps(list(key), separators=(",", ":")): {
                "saved_at": time.time(),
                "products": [asdict(product) for product in products],
            }
            for key, products in self._cache.items()
        }
        document = {"version": 1, "entries": entries}
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._cache_path.with_suffix(self._cache_path.suffix + ".tmp")
            temporary.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self._cache_path)
        except OSError:
            # Caching is an optimization; a locked/read-only cache must not stop the run.
            return


def resolve_components(
    components: Sequence[Component],
    client: MouserSearchClient | None,
    api_problem: str = "",
    print_fn: PrintFn = print,
) -> None:
    total = len(components)
    for index, component in enumerate(components, start=1):
        print_fn(f"[{index}/{total}] {component.display_name} ({component.designators})")
        if component.status == "excluded":
            print_fn(f"    EXCLUDED: {component.reason}")
            continue
        if component.status == "verified" and component.selected is not None:
            try:
                _validate_library_selection(component, client, api_problem)
            except MouserSearchAuthenticationError:
                raise
            except MouserSearchError as exc:
                component.status = "unresolved"
                component.reason = f"Mouser availability check failed: {exc}"
                component.selected = None
            _print_library_result(component, print_fn)
            continue
        if apply_local_library(component):
            try:
                _validate_library_selection(component, client, api_problem)
            except MouserSearchAuthenticationError:
                raise
            except MouserSearchError as exc:
                component.status = "unresolved"
                component.reason = f"Mouser availability check failed: {exc}"
                component.selected = None
            _print_library_result(component, print_fn)
            continue
        if component.reason:
            component.status = "unresolved"
            print_fn(f"    UNRESOLVED: {component.reason}")
            continue
        if client is None:
            component.status = "unresolved"
            component.reason = api_problem or "Mouser Search API is unavailable."
            print_fn(f"    UNRESOLVED: {component.reason}")
            continue
        try:
            _resolve_one(component, client, print_fn)
        except MouserSearchAuthenticationError:
            raise
        except MouserSearchError as exc:
            component.status = "unresolved"
            component.reason = f"Mouser search failed: {exc}"
        if component.status == "verified":
            assert component.selected is not None
            print_fn(
                f"    VERIFIED: {component.selected.manufacturer_part_number} / "
                f"{component.selected.mouser_part_number}, quantity {component.order_quantity}"
            )
        else:
            print_fn(f"    UNRESOLVED: {component.reason}")


def _validate_library_selection(
    component: Component,
    client: MouserSearchClient | None,
    api_problem: str,
) -> None:
    """Require live, sufficient stock before a library part enters the upload.

    Library entries establish identity only.  They must not bypass current
    availability, MOQ, or order-multiple checks and must never create a
    backorder.
    """
    approved = component.selected
    assert approved is not None
    if client is None:
        component.status = "unresolved"
        component.reason = (
            f"Approved Mouser part {approved.mouser_part_number}, but availability "
            f"could not be verified: {api_problem or 'Mouser Search API is unavailable.'}"
        )
        component.suggestions = [
            CandidateSuggestion(
                manufacturer_part_number=approved.manufacturer_part_number,
                mouser_part_number=approved.mouser_part_number,
                manufacturer=approved.manufacturer,
                stock=0,
                product_url=approved.product_url,
                reason="Availability not verified; excluded to prevent a backorder.",
            )
        ]
        component.selected = None
        component.order_quantity = component.requested_quantity
        return

    products = client.search_part_number(approved.mouser_part_number)
    exact = [
        product for product in products
        if _normalize_part_number(product.mouser_part_number)
        == _normalize_part_number(approved.mouser_part_number)
    ]
    if not exact:
        products = client.search_part_number(approved.manufacturer_part_number)
        exact = [
            product for product in products
            if _normalize_part_number(product.manufacturer_part_number)
            == _normalize_part_number(approved.manufacturer_part_number)
        ]
    if not exact:
        component.status = "unresolved"
        component.reason = (
            f"Approved Mouser part {approved.mouser_part_number} was not returned "
            "by the live Mouser search; it was excluded from the upload."
        )
        component.selected = None
        component.order_quantity = component.requested_quantity
        return

    product = max(exact, key=lambda candidate: candidate.stock)
    order_quantity = adjusted_quantity(
        component.requested_quantity,
        product.minimum_order_quantity,
        product.order_multiple,
    )
    if product.stock < order_quantity:
        component.status = "unresolved"
        component.reason = (
            f"Approved Mouser part {product.mouser_part_number} has stock "
            f"{product.stock}, below the full required quantity {order_quantity}; "
            "excluded to prevent a backorder."
        )
        component.suggestions = [
            CandidateSuggestion(
                manufacturer_part_number=product.manufacturer_part_number,
                mouser_part_number=product.mouser_part_number,
                manufacturer=product.manufacturer,
                stock=product.stock,
                product_url=product.product_url,
                reason=component.reason,
            )
        ]
        component.selected = None
        component.order_quantity = component.requested_quantity
        return

    component.warnings = [
        warning for warning in component.warnings
        if "check live Mouser stock" not in warning
    ]
    _select(component, product, "User-approved library identity; live stock verified")


def _print_library_result(component: Component, print_fn: PrintFn) -> None:
    if component.status == "verified" and component.selected is not None:
        print_fn(
            f"    VERIFIED FROM LIBRARY WITH LIVE STOCK: "
            f"{component.selected.manufacturer_part_number} / "
            f"{component.selected.mouser_part_number}, quantity {component.order_quantity}"
        )
    else:
        print_fn(f"    UNRESOLVED: {component.reason}")


def manual_search_query(component: Component) -> str:
    """Build a readable Mouser query from the best trusted BOM specifications."""
    if component.source_mpn:
        return component.source_mpn
    if component.identifier_hints:
        return component.identifier_hints[0]

    terms = [component.value, component.footprint]
    if component.precision:
        terms.append(component.precision)
    elif component.tolerance_percent is not None:
        terms.append(f"{component.tolerance_percent:g}%")
    if component.voltage_v is not None:
        terms.append(f"{component.voltage_v:g}V")
    if component.power_w is not None:
        terms.append(f"{component.power_w:g}W")
    if component.current_a is not None:
        terms.append(f"{component.current_a:g}A")
    if component.dielectric:
        terms.append(component.dielectric)
    if component.component_type and component.component_type != "other":
        terms.append(component.component_type)
    return " ".join(dict.fromkeys(term.strip() for term in terms if term and term.strip()))


def manual_search_url(component: Component) -> str:
    query = manual_search_query(component)
    return f"{MOUSER_DE_SEARCH_ROOT}{quote_plus(query)}" if query else "https://www.mouser.de/"


def _resolve_one(
    component: Component,
    client: MouserSearchClient,
    print_fn: PrintFn,
) -> None:
    searched_products: list[MouserProduct] = []
    for hint in component.identifier_hints:
        products = client.search_part_number(hint)
        searched_products.extend(products)
        exact_products = _deduplicate([
            product
            for product in products
            if _normalize_part_number(product.manufacturer_part_number)
            == _normalize_part_number(hint)
        ])
        if exact_products:
            evaluated = _evaluate_products(component, exact_products, exact_identity=True)
            resolution = _resolve_exact_product(component, evaluated)
            if resolution == "selected":
                return
            if resolution == "parameter_fallback":
                # The MPN field conflicts with the first-field electrical value.
                # For passives, find a part matching that value instead of ordering
                # a demonstrably wrong resistor or capacitor.
                continue
            component.suggestions = _suggestions(
                evaluated, component.requested_quantity, component
            )
            component.status = "unresolved"
            component.reason = "Exact part found, but it is unavailable or explicitly conflicts: " + "; ".join(
                evaluated[0][2][:4]
            )
            return

        # Some BOMs contain a manufacturer family number without order suffixes.
        prefix_products = _deduplicate([
            product
            for product in products
            if _normalize_part_number(product.manufacturer_part_number).startswith(
                _normalize_part_number(hint)
            )
        ])
        prefix_evaluated = _evaluate_products(component, prefix_products, exact_identity=True)
        prefix_compatible = [item for item in prefix_evaluated if not item[2]]
        if prefix_compatible:
            product = _rank_products(
                prefix_compatible, component.requested_quantity, component
            )[0][0]
            _select(component, product, "Manufacturer family match; best in-stock package variant")
            component.warnings.append(
                f"BOM identifier {hint} omitted an order suffix; selected {product.manufacturer_part_number}."
            )
            return

    # A package is not an electrical specification.  Never choose a generic
    # resistor, capacitor, or inductor from footprint alone: doing so can turn
    # an unknown 0402 part into an arbitrary resistance/capacitance/inductance.
    # Exact/user-approved MPN matches above remain valid even when the BOM omits
    # the value because the identity itself is unambiguous.
    if (
        component.component_type in PARAMETER_SUBSTITUTION_TYPES
        and component.value_base is None
    ):
        component.suggestions = []
        component.status = "unresolved"
        component.reason = (
            f"Electrical value is missing for this {component.component_type}; "
            "the footprint alone is insufficient, so no substitute was selected."
        )
        return

    if component.component_type not in PARAMETER_SUBSTITUTION_TYPES:
        component.suggestions = _suggestions(
            _evaluate_products(component, _deduplicate(searched_products), exact_identity=True),
            component.requested_quantity,
            component,
        )
        component.status = "unresolved"
        component.reason = (
            "No exact in-stock manufacturer part was found; non-passive substitutions are not automatic."
            if component.identifier_hints
            else "No manufacturer part number is present; this non-passive part requires manual selection."
        )
        return

    queries = _keyword_queries(component)[:1]
    keyword_products: list[MouserProduct] = []
    for query in queries:
        print_fn(f"    Parameter search: {query}")
        keyword_products = _deduplicate(
            keyword_products + client.search_keyword(query, in_stock_only=True)
        )
        compatible = _compatible_products(component, keyword_products, exact_identity=False)
        if compatible:
            ranked = _rank_products(compatible, component.requested_quantity, component)
            _select(component, ranked[0][0], "Value/footprint parameter match")
            component.warnings.extend(_passive_default_notes(component))
            return

    all_products = _deduplicate(searched_products + keyword_products)
    evaluated = _evaluate_products(component, all_products, exact_identity=False)
    component.suggestions = _suggestions(evaluated, component.requested_quantity, component)
    component.status = "unresolved"
    component.reason = _unresolved_reason(component, evaluated)


def _compatible_products(
    component: Component,
    products: Sequence[MouserProduct],
    exact_identity: bool,
) -> list[tuple[MouserProduct, list[str], list[str]]]:
    return [
        evaluated
        for evaluated in _evaluate_products(component, products, exact_identity)
        if not evaluated[2]
    ]


def _evaluate_products(
    component: Component,
    products: Sequence[MouserProduct],
    exact_identity: bool,
) -> list[tuple[MouserProduct, list[str], list[str]]]:
    return [
        (product, *_compare_component_to_product(component, product, exact_identity))
        for product in products
    ]


def _compare_component_to_product(
    component: Component,
    product: MouserProduct,
    exact_identity: bool,
) -> tuple[list[str], list[str]]:
    notes: list[str] = []
    rejected: list[str] = []
    text = " ".join(
        [product.category, product.description, product.manufacturer_part_number]
        + [f"{name}: {value}" for name, value in product.attributes.items()]
    )
    offered = parse_spec_text(text, component.component_type)

    lifecycle = product.lifecycle_status.casefold()
    if any(word in lifecycle for word in ("obsolete", "discontinued", "end of life", "eol")):
        rejected.append(f"lifecycle is {product.lifecycle_status}")
    adjusted = adjusted_quantity(
        component.requested_quantity,
        product.minimum_order_quantity,
        product.order_multiple,
    )
    if product.stock < adjusted:
        rejected.append(f"stock {product.stock} below required {adjusted}")

    if component.value_base is not None:
        if offered.value_base is None:
            if exact_identity:
                notes.append("value not supplied by API; exact MPN trusted")
            else:
                rejected.append("returned product value is unavailable")
        elif not values_equal(component.value_base, offered.value_base):
            rejected.append(f"value {offered.value or offered.value_base} does not match {component.value}")
        else:
            notes.append(f"value={component.value}")

    if is_standardized_footprint(component.footprint):
        offered_footprint = offered.footprint or normalize_footprint(text)
        if not offered_footprint and component.component_type in {"resistor", "capacitor"}:
            offered_footprint = _embedded_passive_footprint(text)
        if not offered_footprint:
            if exact_identity:
                notes.append("footprint not supplied by API; exact MPN trusted")
            else:
                rejected.append("returned product footprint is unavailable")
        elif offered_footprint.casefold() != component.footprint.casefold():
            rejected.append(f"footprint {offered_footprint} does not match {component.footprint}")
        else:
            notes.append(f"footprint={component.footprint}")

    if component.component_type == "resistor":
        if component.tolerance_percent is not None:
            maximum_tolerance = component.tolerance_percent
            if offered.tolerance_percent is None:
                if exact_identity:
                    notes.append("tolerance not supplied by API; exact MPN trusted")
                else:
                    rejected.append("resistor tolerance is unavailable")
            elif offered.tolerance_percent > maximum_tolerance + 1e-12:
                rejected.append(f"tolerance {offered.tolerance_percent}% exceeds {maximum_tolerance}%")
            else:
                notes.append(f"tolerance<={maximum_tolerance}%")
        if component.power_w is not None:
            if offered.power_w is None:
                if exact_identity:
                    notes.append("power not supplied by API; exact MPN trusted")
                else:
                    rejected.append("power rating is missing")
            elif offered.power_w + 1e-12 < component.power_w:
                rejected.append("power rating is below required/default rating")

    if component.component_type == "capacitor":
        if component.tolerance_percent is not None:
            maximum_tolerance = component.tolerance_percent
            if offered.tolerance_percent is None:
                if exact_identity:
                    notes.append("tolerance not supplied by API; exact MPN trusted")
                else:
                    rejected.append("capacitor tolerance is unavailable")
            elif offered.tolerance_percent > maximum_tolerance + 1e-12:
                rejected.append(f"tolerance {offered.tolerance_percent}% exceeds {maximum_tolerance}%")
        if component.voltage_v is not None:
            if offered.voltage_v is None:
                if exact_identity:
                    notes.append("voltage not supplied by API; exact MPN trusted")
                else:
                    rejected.append("voltage rating is missing")
            elif (
                offered.voltage_v + 1e-12 < component.voltage_v
                and not (exact_identity and component.voltage_is_default)
            ):
                rejected.append("voltage rating is below required/default rating")
            else:
                notes.append(f"voltage>={component.voltage_v:g}V")
        if component.dielectric:
            if not offered.dielectric and exact_identity:
                notes.append("dielectric not supplied by API; exact MPN trusted")
            elif offered.dielectric != component.dielectric:
                rejected.append(f"dielectric {offered.dielectric or 'missing'} does not match {component.dielectric}")
        elif offered.dielectric == "Y5V":
            rejected.append("Y5V dielectric is not accepted as an automatic default")

    if component.component_type == "inductor" and component.current_a is not None:
        if offered.current_a is None and exact_identity:
            notes.append("current rating not supplied by API; exact MPN trusted")
        elif offered.current_a is None or offered.current_a + 1e-12 < component.current_a:
            rejected.append("current rating is below or missing")

    if component.component_type == "crystal":
        if component.load_capacitance_f is not None and offered.load_capacitance_f is not None:
            if not values_equal(component.load_capacitance_f, offered.load_capacitance_f):
                rejected.append("load capacitance does not match")
        if component.precision and offered.precision and component.precision != offered.precision:
            rejected.append("frequency precision does not match")

    if component.component_type == "led" and component.voltage_v is not None:
        if offered.voltage_v is None and exact_identity:
            notes.append("LED voltage not supplied by API; exact MPN trusted")
        elif offered.voltage_v is None or not math.isclose(
            component.voltage_v, offered.voltage_v, rel_tol=0.02, abs_tol=0.05
        ):
            rejected.append("LED forward voltage does not match")

    for wanted, actual, label in (
        (component.pitch_mm, offered.pitch_mm, "pitch"),
        (component.pin_count, offered.pin_count, "pin count"),
    ):
        if wanted is not None:
            if actual is None and exact_identity:
                notes.append(f"{label} not supplied by API; exact MPN trusted")
            elif actual is None or not math.isclose(float(wanted), float(actual), rel_tol=1e-6):
                rejected.append(f"{label} does not match")
    if component.color and not offered.color and exact_identity:
        notes.append("colour not supplied by API; exact MPN trusted")
    elif component.color and offered.color != component.color:
        rejected.append(f"color {offered.color or 'missing'} does not match {component.color}")
    if component.orientation and not offered.orientation and exact_identity:
        notes.append("orientation not supplied by API; exact MPN trusted")
    elif component.orientation and offered.orientation != component.orientation:
        rejected.append("orientation does not match")

    if not exact_identity and component.component_type not in PARAMETER_SUBSTITUTION_TYPES:
        rejected.append("non-passive substitution requires an exact identifier")
    return notes, list(dict.fromkeys(rejected))


def _embedded_passive_footprint(text: str) -> str:
    """Recover case codes embedded in passive MPNs such as WSLP2512..."""
    for package in ("01005", "0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512"):
        if package in text:
            return package
    return ""


def _keyword_queries(component: Component) -> list[str]:
    terms = [component.component_type]
    if component.value:
        terms.append(component.value)
    if component.footprint:
        terms.append(component.footprint)
    if component.precision:
        terms.append(component.precision)
    if component.voltage_v is not None:
        terms.append(f"{component.voltage_v:g}V")
    if component.power_w is not None:
        terms.append(f"{component.power_w:g}W")
    if component.current_a is not None:
        terms.append(f"{component.current_a:g}A")
    if component.dielectric:
        terms.append(component.dielectric)
    if component.color:
        terms.append(component.color)
    if component.orientation:
        terms.append(component.orientation)
    if component.pin_count is not None:
        terms.append(f"{component.pin_count} pin")
    if component.pitch_mm is not None:
        terms.append(f"{component.pitch_mm:g}mm pitch")
    full = " ".join(dict.fromkeys(term for term in terms if term))
    core = " ".join(
        term for term in (component.component_type, component.value, component.footprint) if term
    )
    broad = " ".join(term for term in (component.value, component.footprint) if term)
    if not broad:
        broad = " ".join(
            value for value in (component.original_comment, component.original_description) if value
        )[:180]
    # One specific query per passive keeps the run within Mouser's 30 calls/minute limit.
    return list(dict.fromkeys(query for query in (full, core, broad) if query))


def _unresolved_reason(
    component: Component,
    evaluated: Sequence[tuple[MouserProduct, list[str], list[str]]],
) -> str:
    if not component.identifier_hints and component.component_type not in PARAMETER_SUBSTITUTION_TYPES:
        return "No reliable manufacturer part number; non-passive substitutions are not automatic."
    if not component.value and component.component_type in {"resistor", "capacitor", "inductor", "crystal"}:
        return "Electrical value could not be determined."
    if not evaluated:
        return "Mouser returned no candidates for the available identifiers or parameters."
    best_reasons = evaluated[0][2]
    return "No candidate passed verification: " + "; ".join(best_reasons[:4])


def _resolve_exact_product(
    component: Component,
    evaluated: Sequence[tuple[MouserProduct, list[str], list[str]]],
) -> str:
    """Resolve an exact MPN only when the full adjusted quantity is in stock."""
    if not evaluated:
        return "unresolved"
    ranked = sorted(evaluated, key=lambda item: item[0].stock, reverse=True)
    product, _, reasons = ranked[0]
    value_conflict = any(reason.startswith("value ") for reason in reasons)
    if value_conflict and component.component_type in {"resistor", "capacitor"}:
        component.warnings.append(
            f"Source MPN {product.manufacturer_part_number} conflicts with the first-field value; searched by parameters instead."
        )
        return "parameter_fallback"
    required = adjusted_quantity(
        component.requested_quantity,
        product.minimum_order_quantity,
        product.order_multiple,
    )
    if product.stock < required:
        return "unresolved"

    _select(component, product, "Exact manufacturer part-number match")
    lifecycle = product.lifecycle_status.strip()
    if lifecycle and any(
        word in lifecycle.casefold()
        for word in ("obsolete", "discontinued", "end of life", "eol")
    ):
        component.warnings.append(
            f"Lifecycle warning: {lifecycle}. Exact MPN has positive stock and was retained."
        )
    ignored = [
        reason for reason in reasons
        if not reason.startswith("stock ") and not reason.startswith("lifecycle is ")
    ]
    if ignored:
        component.warnings.append(
            "Exact MPN retained despite API/specification discrepancy: "
            + "; ".join(ignored[:4])
        )
    return "selected"


def _passive_default_notes(component: Component) -> list[str]:
    notes: list[str] = []
    if component.tolerance_percent is None:
        notes.append("BOM tolerance missing; tolerance was not used as a rejection rule.")
    return notes


def _select(component: Component, product: MouserProduct, confidence: str) -> None:
    component.selected = product
    component.status = "verified"
    component.reason = ""
    component.match_confidence = confidence
    component.order_quantity = adjusted_quantity(
        component.requested_quantity,
        product.minimum_order_quantity,
        product.order_multiple,
    )


def adjusted_quantity(requested: int, minimum: int, multiple: int) -> int:
    quantity = max(requested, max(minimum, 1))
    multiple = max(multiple, 1)
    return math.ceil(quantity / multiple) * multiple


def _rank_products(
    evaluated: Sequence[tuple[MouserProduct, list[str], list[str]]],
    requested_quantity: int,
    component: Component | None = None,
) -> list[tuple[MouserProduct, list[str], list[str]]]:
    return sorted(
        evaluated,
        key=lambda item: (
            -len(item[2]),
            _default_preference(component, item[0]),
            item[0].stock >= requested_quantity,
            item[0].stock,
            -item[0].minimum_order_quantity,
        ),
        reverse=True,
    )


def _suggestions(
    evaluated: Sequence[tuple[MouserProduct, list[str], list[str]]],
    requested_quantity: int,
    component: Component | None = None,
) -> list[CandidateSuggestion]:
    suggestions: list[CandidateSuggestion] = []
    for product, _, reasons in _rank_products(evaluated, requested_quantity, component)[:3]:
        suggestions.append(
            CandidateSuggestion(
                manufacturer_part_number=product.manufacturer_part_number,
                mouser_part_number=product.mouser_part_number,
                manufacturer=product.manufacturer,
                stock=product.stock,
                product_url=product.product_url,
                reason="; ".join(reasons[:4]),
            )
        )
    return suggestions


def _default_preference(component: Component | None, product: MouserProduct) -> int:
    if component is None:
        return 0
    text = " ".join(
        [product.category, product.description]
        + [f"{name}: {value}" for name, value in product.attributes.items()]
    )
    offered = parse_spec_text(text, component.component_type)
    score = 0
    if component.tolerance_percent is None and offered.tolerance_percent is not None:
        if component.component_type == "resistor":
            score += 3 if offered.tolerance_percent <= 1 else 1
        elif component.component_type == "capacitor":
            score += 3 if offered.tolerance_percent <= 10 else 2 if offered.tolerance_percent <= 20 else 0
    if component.component_type == "capacitor" and not component.dielectric:
        if component.value_base is not None and component.value_base <= 1e-9:
            score += 4 if offered.dielectric in {"C0G", "NP0"} else 2 if offered.dielectric == "X7R" else 0
        elif component.value_base is not None and component.value_base >= 1e-6:
            score += 4 if offered.dielectric == "X7R" else 3 if offered.dielectric == "X5R" else 0
        else:
            score += 4 if offered.dielectric == "X7R" else 2 if offered.dielectric in {"C0G", "NP0", "X5R"} else 0
    return score


def _products_from_response(response: dict[str, Any]) -> list[MouserProduct]:
    results = response.get("SearchResults") or {}
    return [_product_from_api(part) for part in (results.get("Parts") or [])]


def _product_from_api(part: dict[str, Any]) -> MouserProduct:
    attributes = {
        str(item.get("AttributeName") or "").strip(): str(item.get("AttributeValue") or "").strip()
        for item in (part.get("ProductAttributes") or [])
        if item.get("AttributeName")
    }
    lifecycle = str(part.get("LifecycleStatus") or "").strip()
    if not lifecycle and part.get("IsDiscontinued") is True:
        lifecycle = "Discontinued"
    price_breaks = []
    for item in part.get("PriceBreaks") or []:
        quantity = _integer(item.get("Quantity"), 0)
        unit_price = _decimal_price(
            item.get("PriceWithoutCurrency") or item.get("Price")
        )
        if quantity > 0 and unit_price is not None:
            price_breaks.append(PriceBreak(
                quantity=quantity,
                unit_price=unit_price,
                currency=str(item.get("Currency") or "EUR").strip() or "EUR",
            ))
    return MouserProduct(
        mouser_part_number=str(part.get("MouserPartNumber") or "").strip(),
        manufacturer_part_number=str(part.get("ManufacturerPartNumber") or "").strip(),
        manufacturer=str(part.get("Manufacturer") or part.get("ActualMfrName") or "").strip(),
        description=str(part.get("Description") or "").strip(),
        category=str(part.get("Category") or part.get("MouserProductCategory") or "").strip(),
        stock=_integer(part.get("AvailabilityInStock") or part.get("Availability"), 0),
        minimum_order_quantity=max(_integer(part.get("Min"), 1), 1),
        order_multiple=max(_integer(part.get("Mult"), 1), 1),
        lifecycle_status=lifecycle,
        product_url=str(part.get("ProductDetailUrl") or "").strip(),
        attributes=attributes,
        price_breaks=sorted(price_breaks, key=lambda price: price.quantity),
    )


def _integer(value: Any, default: int) -> int:
    match = re.search(r"\d[\d.,\s]*", str(value or ""))
    return int(re.sub(r"\D", "", match.group(0))) if match else default


def _decimal_price(value: Any) -> float | None:
    text = str(value or "").strip().replace("\u00a0", "")
    match = re.search(r"\d[\d.,]*", text)
    if not match:
        return None
    number = match.group(0)
    if "," in number and "." in number:
        number = number.replace(",", "") if number.rfind(".") > number.rfind(",") else number.replace(".", "").replace(",", ".")
    elif "," in number:
        number = number.replace(",", ".")
    try:
        return float(number)
    except ValueError:
        return None


def _deduplicate(products: Sequence[MouserProduct]) -> list[MouserProduct]:
    unique: dict[str, MouserProduct] = {}
    for product in products:
        unique.setdefault(product.mouser_part_number.casefold(), product)
    return list(unique.values())


def _normalize_part_number(value: str) -> str:
    return re.sub(r"[\s_-]+", "", value).casefold()


def _api_error_text(error: Any) -> str:
    if not isinstance(error, dict):
        return str(error)
    return f"{error.get('Code') or 'API error'}: {error.get('Message') or error.get('ErrorMessage') or 'unknown error'}"


def _compact_error(body: str) -> str:
    try:
        parsed = json.loads(body)
        errors = parsed.get("Errors") or []
        if errors:
            return "; ".join(_api_error_text(error) for error in errors)
    except (json.JSONDecodeError, AttributeError):
        pass
    return " ".join(body.split())[:500] or "no response details"


def _is_key_error(message: str) -> bool:
    lowered = message.casefold()
    return any(
        phrase in lowered
        for phrase in (
            "invalid unique identifier", "invalid api key", "api key is invalid",
            "unauthorized", "not authorized", "authentication",
        )
    )
