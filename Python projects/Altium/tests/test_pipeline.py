import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bom_reader import detect_quantity_basis, read_workbook
from component_library import (
    apply_source_library_overrides,
    expand_project_library_components,
)
from component_parser import parse_and_group_components, parse_spec_text
from comparison_writer import write_supplier_reports
from models import MouserProduct, PriceBreak, RawBomRow
from mouser_search import MouserSearchClient, manual_search_query, resolve_components
from main import _prompt_supplier_mode
from procurement import build_comparison_lines
from xlsx_writer import copy_bom_to_downloads, write_output_workbooks


def product(
    mpn: str = "RC0402FR-0710KL",
    mouser_pn: str = "603-RC0402FR-0710KL",
    description: str = "Thick Film Resistors 10 kOhms 1% 0.063W 0402 SMD",
    category: str = "Thick Film Resistors",
    stock: int = 1000,
    attributes: dict[str, str] | None = None,
) -> MouserProduct:
    return MouserProduct(
        mouser_part_number=mouser_pn,
        manufacturer_part_number=mpn,
        manufacturer="Example Manufacturer",
        description=description,
        category=category,
        stock=stock,
        minimum_order_quantity=1,
        order_multiple=1,
        lifecycle_status="Active",
        product_url="https://example.invalid/product",
        attributes=attributes or {},
    )


class FakeClient:
    def __init__(
        self,
        keyword_products: list[MouserProduct] | None = None,
        part_products: dict[str, list[MouserProduct]] | None = None,
    ) -> None:
        self.keyword_products = keyword_products or []
        self.part_products = part_products or {}
        self.keyword_calls = 0
        self.part_calls = 0

    def search_keyword(self, keyword: str, in_stock_only: bool = True):
        self.keyword_calls += 1
        return self.keyword_products

    def search_part_number(self, part_number: str):
        self.part_calls += 1
        return self.part_products.get(part_number, [])


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")


class ParserTests(unittest.TestCase):
    def test_supplier_mode_question_accepts_a_b_and_c(self) -> None:
        self.assertEqual(_prompt_supplier_mode(lambda _: "a"), "mouser")
        self.assertEqual(_prompt_supplier_mode(lambda _: "b"), "wurth")
        self.assertEqual(_prompt_supplier_mode(lambda _: "c"), "both")

    def test_quantity_detection_and_automatic_headers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "chaotic.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.append(["Comment", "Description", "Designator", "Footprint", "LibRef", "Quantity"])
            sheet.append(["10k", "Resistor 10k 0402", "R1, R2", "RES_0402", "RES_SMD", 2])
            sheet.append(["100nF", "Capacitor 100nF 0402", "C1", "CAP_0402", "Cap_Cer_SMD", 1])
            workbook.save(path)
            workbook.close()

            _, rows, warnings = read_workbook(path, input_fn=lambda _: "1", print_fn=lambda _: None)
            detection = detect_quantity_basis(rows)
            self.assertFalse(warnings)
            self.assertEqual(detection.basis, "per_board")
            self.assertEqual(rows[0].library_reference, "RES_SMD")

    def test_malformed_excel_style_attribute_is_repaired_in_memory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            normal_path = Path(temp_dir) / "normal.xlsx"
            broken_path = Path(temp_dir) / "broken.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.append(["Comment", "Designator", "Quantity"])
            sheet.append(["10k", "R1", 1])
            workbook.save(normal_path)
            workbook.close()

            with ZipFile(normal_path, "r") as source, ZipFile(
                broken_path, "w", ZIP_DEFLATED
            ) as target:
                for info in source.infolist():
                    data = source.read(info.filename)
                    if info.filename == "xl/styles.xml":
                        data = data.replace(b"xfId=", b"xxid=")
                    target.writestr(info, data)

            _, rows, warnings = read_workbook(broken_path, print_fn=lambda _: None)
            self.assertEqual(rows[0].comment, "10k")
            self.assertTrue(any("repaired in memory" in warning for warning in warnings))
            with ZipFile(broken_path, "r") as source:
                self.assertIn(b"xxid=", source.read("xl/styles.xml"))

    def test_passive_duplicates_receive_extra_only_once(self) -> None:
        rows = [
            RawBomRow(2, 2, "R1, R2", "10k", "Resistor 10k 0402", "RES_0402", "RES_SMD"),
            RawBomRow(3, 1, "R3", "10k", "Resistor 10k 0402", "RES_0402", "RES_SMD"),
        ]
        components = parse_and_group_components(rows, boards=20, passive_extra=5)
        self.assertEqual(len(components), 1)
        self.assertEqual(components[0].quantity_per_pcb, 3)
        self.assertEqual(components[0].requested_quantity, 65)

    def test_generic_inductor_library_reference_does_not_merge_values(self) -> None:
        rows = [
            RawBomRow(24, 1, "L8", "24nH", "Inductor 24nH 0402", "0402", "L0402"),
            RawBomRow(25, 1, "L20", "4.7nH", "Inductor 4.7nH 0402", "0402", "L0402"),
            RawBomRow(26, 1, "L21", "3.9nH", "Inductor 3.9nH 0402", "0402", "L0402"),
        ]

        components = parse_and_group_components(rows, boards=5, passive_extra=0)

        self.assertEqual(len(components), 3)
        self.assertEqual([component.designators for component in components], ["L8", "L20", "L21"])
        self.assertEqual([component.value for component in components], ["24nH", "4.7nH", "3.9nH"])
        self.assertTrue(all("L0402" not in component.identifier_hints for component in components))

    def test_extra_does_not_apply_to_ic(self) -> None:
        rows = [RawBomRow(2, 2, "U1, U2", "LT4321", "Controller", "QFN-16", "LT4321")]
        component = parse_and_group_components(rows, boards=20, passive_extra=5)[0]
        self.assertEqual(component.extra, 0)
        self.assertEqual(component.requested_quantity, 40)

    def test_missing_capacitor_voltage_uses_package_aware_common_rating(self) -> None:
        rows = [
            RawBomRow(2, 1, "C1", "1uF", "Capacitor 1uF 0402", "0402"),
            RawBomRow(3, 1, "C2", "4.7uF", "Capacitor 4.7uF 0402", "0402"),
        ]
        components = parse_and_group_components(rows, boards=5, passive_extra=0)
        self.assertEqual([component.voltage_v for component in components], [16.0, 6.3])
        self.assertTrue(all(component.voltage_is_default for component in components))

    def test_first_value_wins_on_conflict_and_dnp_is_preserved(self) -> None:
        rows = [
            RawBomRow(2, 2, "C1, C2", "470nF", "Capacitor 100nF 0603", "CAP_0603", "Cap_Cer_SMD"),
            RawBomRow(3, 1, "R1", "NC", "Resistor 10k 0402", "RES_0402", "RES_SMD"),
        ]
        components = parse_and_group_components(rows, boards=10, passive_extra=5)
        self.assertEqual(components[0].value, "470nF")
        self.assertTrue(any("Conflicting electrical values" in warning for warning in components[0].warnings))
        self.assertEqual(components[1].status, "excluded")
        self.assertEqual(components[1].requested_quantity, 0)

    def test_current_sense_leading_decimal_is_not_zero(self) -> None:
        spec = parse_spec_text("Current Sense Resistor .0025ohm 1% 2512", "resistor")
        self.assertAlmostEqual(spec.value_base or 0, 0.0025)

    def test_word_watt_power_rating_is_parsed(self) -> None:
        spec = parse_spec_text("Current Sense Resistor .0025ohm 1% 3watt 2512", "resistor")
        self.assertEqual(spec.power_w, 3)

    def test_part_number_suffix_is_not_parsed_as_current(self) -> None:
        spec = parse_spec_text("SMAJ58A-TR TVS 58V", "diode")
        self.assertIsNone(spec.current_a)
        self.assertEqual(spec.voltage_v, 58)

    def test_comma_suffixed_manufacturer_part_number_is_preserved(self) -> None:
        component = parse_and_group_components(
            [
                RawBomRow(
                    2,
                    2,
                    "VT1, VT2",
                    "2N7002BKW,115",
                    "N-CH MOSFET SOT-323",
                    "SOT65P220X100-3N",
                    "2N7002BKW,115",
                )
            ],
            boards=5,
            passive_extra=0,
        )[0]
        self.assertEqual(component.identifier_hints, ["2N7002BKW,115"])

    def test_comma_between_specs_does_not_change_three_amps_to_point_three(self) -> None:
        spec = parse_spec_text("Regulator 5.5V,3A", "integrated circuit")
        self.assertEqual(spec.current_a, 3)

    def test_catalogue_number_inside_description_becomes_identifier_hint(self) -> None:
        component = parse_and_group_components(
            [
                RawBomRow(
                    2,
                    1,
                    "C1",
                    "47uF",
                    "Ceramic capacitor 47uF 0805, 885012107006",
                    "CAP_0805",
                    "Cap_Cer_SMD",
                )
            ],
            boards=1,
            passive_extra=0,
        )[0]
        self.assertIn("885012107006", component.identifier_hints)

    def test_p_designator_is_connector_and_numeric_footprint_is_identifier(self) -> None:
        component = parse_and_group_components(
            [
                RawBomRow(
                    2, 1, "P1", "RASPBERRY_PI_5", "Raspberry Pi header",
                    "610040243021", "RASPBERRY_PI_5",
                )
            ],
            boards=1,
            passive_extra=0,
        )[0]
        self.assertEqual(component.component_type, "connector")
        self.assertEqual(component.identifier_hints, ["610040243021"])


class MatchingTests(unittest.TestCase):
    def test_passives_without_values_are_never_selected_from_footprint_alone(self) -> None:
        rows = [
            RawBomRow(2, 1, "R1", "R0402", "Resistor 0402 package", "RESC1005X03N", "R0402"),
            RawBomRow(3, 1, "C1", "C0603", "Capacitor 0603 package", "CAPC1608X04N", "C0603"),
            RawBomRow(4, 1, "L1", "L0402", "Inductor 0402 package", "INDC1005X04N", "L0402"),
        ]
        components = parse_and_group_components(rows, boards=5, passive_extra=0)
        client = FakeClient(keyword_products=[product()])

        resolve_components(components, client, print_fn=lambda _: None)

        self.assertTrue(all(component.status == "unresolved" for component in components))
        self.assertTrue(all("Electrical value is missing" in component.reason for component in components))
        self.assertEqual(client.keyword_calls, 0)

    def test_offline_search_query_uses_component_parameters(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 1, "C1", "10uF", "Ceramic capacitor 10uF 10V 0402", "CAP_0402")],
            boards=20,
            passive_extra=5,
        )[0]
        query = manual_search_query(component)
        self.assertIn("10uF", query)
        self.assertIn("0402", query)
        self.assertIn("10V", query)

    def test_resistor_is_selected_by_strict_parameters(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 1, "R1", "10k", "Resistor 10k 0402", "RES_0402", "RES_SMD")],
            boards=20,
            passive_extra=5,
        )[0]
        resolve_components([component], FakeClient(keyword_products=[product()]), print_fn=lambda _: None)
        self.assertEqual(component.status, "verified")
        self.assertEqual(component.order_quantity, 25)
        self.assertTrue(any("tolerance was not used" in warning for warning in component.warnings))

    def test_inductor_is_selected_by_value_and_footprint(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 1, "L1", "4.7nH", "Inductor 4.7nH 0402", "0402", "L0402")],
            boards=5,
            passive_extra=0,
        )[0]
        candidate = product(
            mpn="LQG15HS4N7S02D",
            mouser_pn="81-LQG15HS4N7S02D",
            description="Fixed Inductors 4.7nH 0402 SMD",
            category="Fixed Inductors",
        )
        resolve_components([component], FakeClient(keyword_products=[candidate]), print_fn=lambda _: None)
        self.assertEqual(component.status, "verified")
        self.assertEqual(component.selected.mouser_part_number, "81-LQG15HS4N7S02D")

    def test_capacitor_without_voltage_uses_common_default(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 1, "C1", "100nF", "Ceramic capacitor 100nF 0402", "CAP_0402", "Cap_Cer_SMD")],
            boards=20,
            passive_extra=5,
        )[0]
        candidate = product(
            mpn="C0402X7R100NF50V",
            mouser_pn="111-C0402X7R100NF50V",
            description="MLCC 100nF 50V X7R 20% 0402 SMD",
            category="Multilayer Ceramic Capacitors MLCC",
        )
        resolve_components([component], FakeClient(keyword_products=[candidate]), print_fn=lambda _: None)
        self.assertEqual(component.status, "verified")
        self.assertEqual(component.voltage_v, 50)
        self.assertTrue(component.voltage_is_default)

    def test_exact_ic_identity_and_package_are_verified(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 1, "U1", "LT4321", "PoE Ideal Diode Controller", "QFN-16", "LT4321")],
            boards=10,
            passive_extra=5,
        )[0]
        candidate = product(
            mpn="LT4321",
            mouser_pn="584-LT4321",
            description="PoE Ideal Diode Bridge Controller QFN-16",
            category="Power Management ICs",
        )
        client = FakeClient(part_products={"LT4321": [candidate]})
        resolve_components([component], client, print_fn=lambda _: None)
        self.assertEqual(component.status, "verified")
        self.assertEqual(component.extra, 0)

    def test_exact_led_is_trusted_when_api_omits_colour(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 1, "D1", "150040VS73240", "LED GREEN CLEAR", "LED_0402", "150040VS73240")],
            boards=10,
            passive_extra=0,
        )[0]
        candidate = product(
            mpn="150040VS73240",
            mouser_pn="710-150040VS73240",
            description="SMD LED",
            category="LED",
        )
        client = FakeClient(part_products={"150040VS73240": [candidate]})
        resolve_components([component], client, print_fn=lambda _: None)
        self.assertEqual(component.status, "verified")
        self.assertEqual(client.keyword_calls, 0)

    def test_exact_part_with_insufficient_stock_is_unresolved(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 2, "Q1, Q2", "NVMFS6H848NLT1G", "MOSFET", "SO8FL", "NVMFS6H848NLT1G")],
            boards=50,
            passive_extra=0,
        )[0]
        candidate = product(
            mpn="NVMFS6H848NLT1G",
            mouser_pn="863-NVMFS6H848NLT1G",
            description="MOSFETs T8 80V LL SO8FL",
            category="MOSFETs",
            stock=64,
        )
        resolve_components(
            [component],
            FakeClient(part_products={"NVMFS6H848NLT1G": [candidate]}),
            print_fn=lambda _: None,
        )
        self.assertEqual(component.status, "unresolved")
        self.assertIsNone(component.selected)
        self.assertIn("stock 64 below required 100", component.reason)

    def test_exact_eol_part_with_stock_is_resolved_with_warning(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 1, "C1", "AEK0608100M080R", "Polarised capacitor", "CAPAE", "AEK0608100M080R")],
            boards=50,
            passive_extra=10,
        )[0]
        candidate = product(
            mpn="AEK0608100M080R",
            mouser_pn="581-AEK0608100M080R",
            description="80V 10uF 20%",
            category="Aluminium Electrolytic Capacitors",
            stock=462,
        )
        candidate.lifecycle_status = "End of Life"
        resolve_components(
            [component],
            FakeClient(part_products={"AEK0608100M080R": [candidate]}),
            print_fn=lambda _: None,
        )
        self.assertEqual(component.status, "verified")
        self.assertTrue(any("lifecycle" in warning.casefold() or "end of life" in warning.casefold() for warning in component.warnings))

    def test_wrong_passive_source_mpn_falls_back_to_correct_parameters(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 1, "R1", "2.5mΩ", "Current Sense 3watt .0025ohm 1%", "RES_2512", "580060763005")],
            boards=50,
            passive_extra=10,
        )[0]
        wrong = product(
            mpn="580060763005",
            mouser_pn="710-580060763005",
            description="Current Sense 7mOhms 1% 1W 2512",
            category="Current Sense Resistors",
        )
        correct = product(
            mpn="WSLP25122L500FEK",
            mouser_pn="71-WSLP25122L500FEK",
            description="Current Sense 2.5mOhms 1% 3W 2512",
            category="Current Sense Resistors",
        )
        client = FakeClient(
            keyword_products=[correct],
            part_products={"580060763005": [wrong]},
        )
        resolve_components([component], client, print_fn=lambda _: None)
        self.assertEqual(component.status, "verified")
        self.assertEqual(component.selected.manufacturer_part_number, "WSLP25122L500FEK")
        self.assertEqual(client.keyword_calls, 1)

    def test_generic_header_does_not_waste_keyword_calls(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 1, "P2", "Header 2X2", "Header, dual row", "RHDR_2X2", "Header 2X2")],
            boards=10,
            passive_extra=0,
        )[0]
        client = FakeClient()
        resolve_components([component], client, print_fn=lambda _: None)
        self.assertEqual(component.status, "unresolved")
        self.assertEqual(client.keyword_calls, 0)

    def test_user_approved_library_mappings_are_unresolved_offline(self) -> None:
        rows = [
            RawBomRow(2, 1, "P2", "Header 2X2", "", "RHDR4W80P254_2X2_558X508X850P"),
            RawBomRow(3, 1, "P3", "653004114822", "", "653004114822"),
            RawBomRow(4, 1, "P5", "Header 2", "", "HDR1X2"),
            RawBomRow(5, 1, "Y2", "32MHz", "Crystal", "NX2016SA32MEXS00ACS06465", "NX2016SA32MEXS00"),
        ]
        components = parse_and_group_components(rows, boards=50, passive_extra=0)
        resolve_components(components, client=None, api_problem="offline", print_fn=lambda _: None)
        self.assertTrue(all(component.status == "unresolved" for component in components))
        self.assertTrue(all(component.selected is None for component in components))
        self.assertTrue(all("availability could not be verified" in component.reason for component in components))

    def test_stx_cr2430_expands_to_two_approved_contacts(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 1, "X1", "CR2430", "Battery contacts", "CR2430", "CR2430")],
            boards=5,
            passive_extra=0,
        )[0]
        expanded = expand_project_library_components([component], Path("Its.xlsx"))
        client = FakeClient(part_products={
            "534-112": [product(mpn="112", mouser_pn="534-112", stock=500)],
            "534-110": [product(mpn="110", mouser_pn="534-110", stock=500)],
        })
        resolve_components(expanded, client=client, print_fn=lambda _: None)
        self.assertEqual(len(expanded), 2)
        self.assertEqual(
            [item.selected.mouser_part_number for item in expanded],
            ["534-112", "534-110"],
        )
        self.assertTrue(all(item.order_quantity == 5 for item in expanded))

    def test_stx_missing_values_and_package_are_corrected_from_project_library(self) -> None:
        rows = [
            RawBomRow(
                3, 2, "C3, C6", "C0603", "Capacitor 0603 package",
                "CAPC1608X04N", "C0603",
            ),
            RawBomRow(
                19, 1, "D4", "ATECC608A", "",
                "QFN50P300X200X60_HS-9N", "ATECC608A",
            ),
            RawBomRow(
                32, 9, "R2, R7, R8, R9, R10, R11, R12, R14, R15",
                "R0402", "Resistor 0402 package", "RESC1005X03N", "R0402",
            ),
        ]
        corrected, warnings = apply_source_library_overrides(rows, Path("Its.xlsx"))
        components = parse_and_group_components(corrected, boards=5, passive_extra=0)
        client = FakeClient(part_products={
            "963-MCASL168BB5106MT": [product(
                mpn="MCASL168BB5106MTNA01",
                mouser_pn="963-MCASL168BB5106MT",
                stock=500,
            )],
            "556-ATECC608AMAHDAS": [product(
                mpn="ATECC608A-MAHDA-S",
                mouser_pn="556-ATECC608AMAHDAS",
                stock=500,
            )],
            "603-RC0402FR-07200RL": [product(
                mpn="RC0402FR-07200RL",
                mouser_pn="603-RC0402FR-07200RL",
                stock=500,
            )],
        })
        resolve_components(components, client=client, print_fn=lambda _: None)
        by_designator = {component.designators: component for component in components}

        capacitor = by_designator["C3, C6"]
        self.assertEqual(capacitor.value, "10uF")
        self.assertEqual(capacitor.footprint, "0603")
        self.assertEqual(capacitor.selected.mouser_part_number, "963-MCASL168BB5106MT")
        self.assertEqual(capacitor.order_quantity, 10)

        secure_element = by_designator["D4"]
        self.assertEqual(secure_element.selected.mouser_part_number, "556-ATECC608AMAHDAS")
        self.assertEqual(secure_element.order_quantity, 5)

        resistor = by_designator["R2, R7, R8, R9, R10, R11, R12, R14, R15"]
        self.assertEqual(resistor.value, "200ohm")
        self.assertEqual(resistor.selected.mouser_part_number, "603-RC0402FR-07200RL")
        self.assertEqual(resistor.order_quantity, 45)
        self.assertEqual(len(warnings), 3)

    def test_out_of_stock_user_library_part_is_unresolved(self) -> None:
        component = parse_and_group_components(
            [
                RawBomRow(
                    40, 2, "VT1, VT2", "2N7002BKW,115", "MOSFET",
                    "SOT65P220X100-3N", "2N7002BKW,115",
                )
            ],
            boards=5,
            passive_extra=0,
        )[0]
        client = FakeClient(part_products={
            "771-2N7002BKW115": [product(
                mpn="2N7002BKW,115",
                mouser_pn="771-2N7002BKW115",
                stock=0,
            )],
        })

        resolve_components([component], client=client, print_fn=lambda _: None)

        self.assertEqual(component.status, "unresolved")
        self.assertIsNone(component.selected)
        self.assertIn("prevent a backorder", component.reason)

    def test_stx_designator_values_and_l24_replacement_are_project_scoped(self) -> None:
        rows = [
            RawBomRow(5, 5, "C8, C9, C10, C14, C15", "C0402", "Capacitor 0402 package", "CAPC1005X04N", "C0402"),
            RawBomRow(11, 2, "C37, C38", "C0402", "Capacitor 0402 package", "CAPC1005X04N", "C0402"),
            RawBomRow(29, 1, "L24", "2.2uH", "Inductor 2.2uH 0402 SMD", "0402", "L0402"),
            RawBomRow(31, 1, "R1", "R0402", "Resistor 0402 package", "RESC1005X03N", "R0402"),
            RawBomRow(33, 1, "R4", "R0402", "Resistor 0402 package", "RESC1005X03N", "R0402"),
            RawBomRow(34, 3, "R5, R6, R16", "R0402", "Resistor 0402 package", "RESC1005X03N", "R0402"),
            RawBomRow(36, 1, "R17", "R0402", "Resistor 0402 package", "RESC1005X03N", "R0402"),
        ]
        corrected, warnings = apply_source_library_overrides(rows, Path("Its.xlsx"))
        components = parse_and_group_components(corrected, boards=5, passive_extra=0)
        by_designator = {component.designators: component for component in components}

        self.assertEqual(by_designator["C8, C9, C10, C14, C15"].value, "100nF")
        self.assertEqual(by_designator["C37, C38"].value, "5pF")
        self.assertEqual(by_designator["C37, C38"].source_mpn, "04025U5R0BAT2A")
        self.assertEqual(by_designator["R1"].value, "226kohm")
        self.assertEqual(by_designator["R4; R5, R6, R16"].value, "10kohm")
        self.assertEqual(by_designator["R17"].value, "47kohm")
        self.assertEqual(by_designator["L24"].source_mpn, "LSCND1006HKT2R2MF")
        self.assertEqual(len(warnings), 7)

        client = FakeClient(part_products={
            "04025U5R0BAT2A": [product(
                mpn="04025U5R0BAT2A",
                mouser_pn="581-04025U5R0BAT2A",
                description="50V 5pF C0G 0402",
                category="MLCC",
                stock=500,
            )],
            "LSCND1006HKT2R2MF": [product(
                mpn="LSCND1006HKT2R2MF",
                mouser_pn="963-LSCND1006HKT2R2F",
                description="2.2uH 20% 0402 power inductor",
                category="Power Inductors",
                stock=500,
            )],
        })
        resolve_components(
            [by_designator["C37, C38"], by_designator["L24"]],
            client=client,
            print_fn=lambda _: None,
        )
        self.assertEqual(
            by_designator["C37, C38"].selected.mouser_part_number,
            "581-04025U5R0BAT2A",
        )
        self.assertEqual(
            by_designator["L24"].selected.mouser_part_number,
            "963-LSCND1006HKT2R2F",
        )

    def test_stx_d5_conflict_is_forced_unresolved(self) -> None:
        component = parse_and_group_components(
            [
                RawBomRow(
                    20, 1, "D5", "MAX17220", "MAX17222 boost converter",
                    "SOT95P280X100-6N", "MAX17222",
                )
            ],
            boards=5,
            passive_extra=0,
        )[0]
        corrected = expand_project_library_components([component], Path("Its.xlsx"))
        self.assertEqual(corrected[0].status, "unresolved")
        self.assertIn("MAX17220", corrected[0].reason)
        self.assertIn("MAX17222", corrected[0].reason)

    def test_non_stx_cr2430_remains_unresolved_with_two_contact_note(self) -> None:
        component = parse_and_group_components(
            [RawBomRow(2, 1, "X1", "CR2430", "Battery contacts", "CR2430", "CR2430")],
            boards=5,
            passive_extra=0,
        )[0]
        expanded = expand_project_library_components([component], Path("AnotherProject.xlsx"))
        self.assertEqual(len(expanded), 1)
        self.assertEqual(expanded[0].status, "unresolved")
        self.assertIn("two separate battery contacts", expanded[0].reason)

    @patch("mouser_search.urlopen")
    def test_search_api_payload_uses_exact_part_search(self, mocked_open) -> None:
        mocked_open.return_value = FakeResponse({"Errors": [], "SearchResults": {"Parts": []}})
        MouserSearchClient("test-key", print_fn=lambda _: None).search_part_number("ABC-123")
        request = mocked_open.call_args.args[0]
        body = json.loads(request.data)
        self.assertIn("/search/partnumber", request.full_url)
        self.assertEqual(body["SearchByPartRequest"]["partSearchOptions"], "Exact")

    @patch("mouser_search.urlopen")
    def test_search_results_are_reused_from_disk_cache(self, mocked_open) -> None:
        mocked_open.return_value = FakeResponse({
            "Errors": [],
            "SearchResults": {
                "Parts": [{
                    "MouserPartNumber": "1-ABC-123",
                    "ManufacturerPartNumber": "ABC-123",
                    "Manufacturer": "Example",
                    "AvailabilityInStock": "100",
                    "Min": 1,
                    "Mult": 1,
                    "PriceBreaks": [
                        {"Quantity": 1, "Price": "1,20 EUR", "Currency": "EUR"},
                        {"Quantity": 50, "Price": "0.80 EUR", "Currency": "EUR"},
                    ],
                }]
            },
        })
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "search-cache.json"
            first = MouserSearchClient("test-key", cache_path=cache_path).search_part_number("ABC-123")
            self.assertEqual(first[0].price_breaks[0].unit_price, 1.2)
            self.assertTrue(cache_path.is_file())
            mocked_open.reset_mock()
            result = MouserSearchClient("test-key", cache_path=cache_path).search_part_number("ABC-123")
            self.assertEqual(result[0].price_breaks[1].unit_price, 0.8)
            mocked_open.assert_not_called()


class WriterTests(unittest.TestCase):
    def test_two_workbooks_and_upload_sheet_are_created(self) -> None:
        verified = parse_and_group_components(
            [RawBomRow(2, 1, "R1", "10k", "Resistor 10k 0402", "RES_0402", "RES_SMD")],
            boards=20,
            passive_extra=5,
        )[0]
        resolve_components([verified], FakeClient(keyword_products=[product()]), print_fn=lambda _: None)
        unresolved = parse_and_group_components(
            [RawBomRow(3, 1, "C1", "100nF", "Capacitor 100nF 0402", "CAP_0402", "Cap_Cer_SMD")],
            boards=20,
            passive_extra=5,
        )[0]
        unresolved.reason = "Capacitor voltage is missing."
        excluded = parse_and_group_components(
            [RawBomRow(4, 1, "R2", "DNP", "Do not populate", "RES_0402")],
            boards=20,
            passive_extra=5,
        )[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir)
            source = output / "source.xlsx"
            source.touch()
            bom_path, unresolved_path = write_output_workbooks(
                output, source, [verified, unresolved, excluded], 20, 5, [], "test"
            )
            self.assertEqual(bom_path.name, "MOUSER_source.xlsx")
            self.assertEqual(bom_path.parent.name, "MOUSER")
            self.assertEqual(unresolved_path.name, "UNRESOLVED_source.xlsx")
            self.assertEqual(unresolved_path.parent.name, "UNRESOLVED")
            self.assertTrue(bom_path.is_file())
            self.assertTrue(unresolved_path.is_file())
            self.assertTrue((output / "TXT" / "UNRESOLVED_source.txt").is_file())
            workbook = load_workbook(bom_path, read_only=True, data_only=True)
            self.assertEqual(
                workbook.sheetnames,
                ["Mouser Upload", "Summary", "Mouser BOM", "Source Trace"],
            )
            self.assertEqual(workbook.active.title, "Mouser Upload")
            self.assertEqual(workbook["Mouser Upload"]["A2"].value, "603-RC0402FR-0710KL")
            self.assertEqual(workbook["Mouser Upload"]["B2"].value, 25)
            self.assertIn("mouser.de/c/?q=", workbook["Mouser BOM"]["P3"].value)
            summary_rows = list(workbook["Summary"].values)
            self.assertTrue(
                any(
                    row[0] == "Excel row 4" and "R2" in row[1] and "DNP" in row[1]
                    for row in summary_rows
                    if len(row) >= 2 and row[0] and row[1]
                )
            )
            workbook.close()
            downloads_copy = copy_bom_to_downloads(bom_path, source, output / "Downloads")
            self.assertEqual(downloads_copy.name, "MOUSER_source.xlsx")
            self.assertTrue(downloads_copy.is_file())
            redirected_home = output / "user"
            redirected_downloads = redirected_home / "Downloads"
            redirected_downloads.mkdir(parents=True)
            nested_source = redirected_home / "project" / "bom_current" / "original.xlsx"
            nested_source.parent.mkdir(parents=True)
            nested_source.touch()
            redirected_copy = copy_bom_to_downloads(bom_path, nested_source)
            self.assertEqual(
                redirected_copy,
                redirected_downloads / "MOUSER_original.xlsx",
            )
            second_source = output / "second board.xlsx"
            second_source.touch()
            second_bom, second_unresolved = write_output_workbooks(
                output, second_source, [verified, unresolved, excluded], 20, 5, [], "test"
            )
            self.assertEqual(second_bom.name, "MOUSER_second board.xlsx")
            self.assertEqual(
                second_unresolved.name,
                "UNRESOLVED_second board.xlsx",
            )
            self.assertTrue(bom_path.is_file())
            self.assertTrue((output / "TXT" / "UNRESOLVED_second board.txt").is_file())

            verified.selected.price_breaks = [
                PriceBreak(quantity=1, unit_price=0.10),
                PriceBreak(quantity=20, unit_price=0.08),
            ]
            wurth_component = parse_and_group_components(
                [RawBomRow(5, 1, "P3", "653004114822", "", "653004114822")],
                boards=20,
                passive_extra=0,
            )[0]
            resolve_components([wurth_component], None, "offline", print_fn=lambda _: None)
            comparison_lines = build_comparison_lines(
                [verified, unresolved, wurth_component],
                "Wurth API not configured",
            )
            comparison_path, wurth_path, wurth_text_path = write_supplier_reports(
                output,
                source,
                comparison_lines,
                "Wurth API not configured",
            )
            self.assertTrue(comparison_path.is_file())
            self.assertEqual(wurth_path.parent.name, "WURTH")
            self.assertTrue(wurth_text_path.is_file())
            self.assertIn("653004114822", wurth_text_path.read_text(encoding="utf-8"))
            self.assertIn(
                "WURTH_source.txt",
                (output / "TXT" / "WURTH.txt").read_text(encoding="utf-8"),
            )
            workbook = load_workbook(unresolved_path, read_only=True, data_only=True)
            self.assertEqual(workbook["Unresolved"].max_row, 2)
            workbook.close()


if __name__ == "__main__":
    unittest.main()
