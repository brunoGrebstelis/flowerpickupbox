import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bom_reader import detect_quantity_basis, read_workbook
from component_parser import parse_and_group_components, parse_spec_text
from models import MouserProduct, RawBomRow
from mouser_search import MouserSearchClient, manual_search_query, resolve_components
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

    def test_passive_duplicates_receive_extra_only_once(self) -> None:
        rows = [
            RawBomRow(2, 2, "R1, R2", "10k", "Resistor 10k 0402", "RES_0402", "RES_SMD"),
            RawBomRow(3, 1, "R3", "10k", "Resistor 10k 0402", "RES_0402", "RES_SMD"),
        ]
        components = parse_and_group_components(rows, boards=20, passive_extra=5)
        self.assertEqual(len(components), 1)
        self.assertEqual(components[0].quantity_per_pcb, 3)
        self.assertEqual(components[0].requested_quantity, 65)

    def test_extra_does_not_apply_to_ic(self) -> None:
        rows = [RawBomRow(2, 2, "U1, U2", "LT4321", "Controller", "QFN-16", "LT4321")]
        component = parse_and_group_components(rows, boards=20, passive_extra=5)[0]
        self.assertEqual(component.extra, 0)
        self.assertEqual(component.requested_quantity, 40)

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

    def test_exact_positive_stock_is_resolved_even_when_short(self) -> None:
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
        self.assertEqual(component.status, "verified")
        self.assertEqual(component.order_quantity, 100)
        self.assertTrue(any("Stock shortage" in warning for warning in component.warnings))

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

    def test_user_approved_component_library_mappings_are_resolved_offline(self) -> None:
        rows = [
            RawBomRow(2, 1, "P2", "Header 2X2", "", "RHDR4W80P254_2X2_558X508X850P"),
            RawBomRow(3, 1, "P3", "653004114822", "", "653004114822"),
            RawBomRow(4, 1, "P5", "Header 2", "", "HDR1X2"),
        ]
        components = parse_and_group_components(rows, boards=50, passive_extra=0)
        resolve_components(components, client=None, api_problem="offline", print_fn=lambda _: None)
        selected = {
            component.designators: component.selected.mouser_part_number
            for component in components
        }
        self.assertEqual(selected["P2"], "485-4855")
        self.assertEqual(selected["P3"], "710-653004114822")
        self.assertEqual(selected["P5"], "179-SSK01MPH254A2")
        self.assertTrue(all(component.order_quantity == 50 for component in components))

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
        mocked_open.return_value = FakeResponse({"Errors": [], "SearchResults": {"Parts": []}})
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "search-cache.json"
            MouserSearchClient("test-key", cache_path=cache_path).search_part_number("ABC-123")
            self.assertTrue(cache_path.is_file())
            mocked_open.reset_mock()
            result = MouserSearchClient("test-key", cache_path=cache_path).search_part_number("ABC-123")
            self.assertEqual(result, [])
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
            self.assertEqual(unresolved_path.name, "MOUSER_source_unresolved.xlsx")
            self.assertTrue(bom_path.is_file())
            self.assertTrue(unresolved_path.is_file())
            self.assertTrue((output / "MOUSER_source_unresolved.txt").is_file())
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
                "MOUSER_second board_unresolved.xlsx",
            )
            self.assertTrue(bom_path.is_file())
            self.assertTrue((output / "MOUSER_second board_unresolved.txt").is_file())
            workbook = load_workbook(unresolved_path, read_only=True, data_only=True)
            self.assertEqual(workbook["Unresolved"].max_row, 2)
            workbook.close()


if __name__ == "__main__":
    unittest.main()
