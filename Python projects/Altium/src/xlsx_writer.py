"""Create the structured Mouser BOM and unresolved-parts Excel workbooks."""

from __future__ import annotations

from pathlib import Path
from shutil import copy2
from typing import Iterable, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from component_parser import parse_spec_text
from models import Component
from mouser_search import manual_search_url


HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(color="FFFFFF", bold=True)
VERIFIED_FILL = PatternFill("solid", fgColor="C6EFCE")
VERIFIED_WARNING_FILL = PatternFill("solid", fgColor="FCE4D6")
UNRESOLVED_FILL = PatternFill("solid", fgColor="FFEB9C")
EXCLUDED_FILL = PatternFill("solid", fgColor="E7E6E6")


LOGICAL_BOM_HEADERS = [
    "Status", "Designators", "Manufacturer", "Manufacturer Part Number",
    "Mouser Part Number", "Value", "Footprint", "Precision / Tolerance",
    "Voltage (V)", "Power (W)", "Quantity per PCB", "PCB Count",
    "Extra R/C Pieces", "Final Quantity", "Mouser Stock",
    "Mouser Product / Search", "Notes / Reason",
]


ALL_COMPONENT_HEADERS = [
    "Status", "Component Type", "Designators", "Manufacturer",
    "Manufacturer Part Number", "Source Identifier Hints", "Mouser Part Number", "Value", "Footprint",
    "Precision / Tolerance", "Voltage (V)", "Power (W)", "Current (A)",
    "Dielectric", "Quantity per PCB", "PCB Count", "Extra R/C Pieces",
    "Requested Quantity", "Mouser Order Quantity", "Mouser Stock", "MOQ",
    "Order Multiple", "Lifecycle", "Match Confidence", "Mouser Product / Search",
    "Source Excel Rows", "Original Comment", "Original Description",
    "Original Footprint", "Original LibRef", "Notes / Reason",
]


UNRESOLVED_HEADERS = [
    "Component Type", "Designators", "Parsed Value", "Parsed Footprint",
    "Precision / Tolerance", "Voltage (V)", "Power (W)", "Current (A)",
    "Required Quantity", "Source MPN / Identifier Hints", "Original Comment",
    "Original Description", "Original Footprint", "Original LibRef",
    "Source Excel Rows", "Reason", "Mouser Search",
    "Candidate 1 MPN", "Candidate 1 Mouser PN", "Candidate 1 Manufacturer",
    "Candidate 1 Stock", "Candidate 1 Rejection", "Candidate 1 URL",
    "Candidate 2 MPN", "Candidate 2 Mouser PN", "Candidate 2 Manufacturer",
    "Candidate 2 Stock", "Candidate 2 Rejection", "Candidate 2 URL",
    "Candidate 3 MPN", "Candidate 3 Mouser PN", "Candidate 3 Manufacturer",
    "Candidate 3 Stock", "Candidate 3 Rejection", "Candidate 3 URL",
]


def write_output_workbooks(
    output_dir: Path,
    source_file: Path,
    components: Sequence[Component],
    boards: int,
    passive_extra: int,
    parser_warnings: Sequence[str],
    api_status: str,
) -> tuple[Path, Path]:
    mouser_dir = output_dir / "MOUSER"
    unresolved_dir = output_dir / "UNRESOLVED"
    text_dir = output_dir / "TXT"
    for directory in (mouser_dir, unresolved_dir, text_dir):
        directory.mkdir(parents=True, exist_ok=True)
    output_name = _safe_output_name(source_file.stem)
    bom_path = mouser_dir / f"MOUSER_{output_name}.xlsx"
    unresolved_path = unresolved_dir / f"UNRESOLVED_{output_name}.xlsx"
    _write_main_workbook(
        bom_path,
        source_file,
        components,
        boards,
        passive_extra,
        parser_warnings,
        api_status,
    )
    _write_unresolved_workbook(unresolved_path, source_file, components)
    _write_unresolved_text(
        text_dir / f"UNRESOLVED_{output_name}.txt",
        source_file,
        components,
    )
    return bom_path, unresolved_path


def _safe_output_name(source_stem: str) -> str:
    cleaned = "".join(
        "_" if character in '<>:"/\\|?*' else character
        for character in source_stem.strip()
    )
    return cleaned or "BOM"


def copy_bom_to_downloads(
    bom_path: Path,
    source_file: Path,
    downloads_dir: Path | None = None,
) -> Path:
    """Copy the finished Mouser workbook using the source BOM's original name."""
    destination_dir = downloads_dir or _find_downloads_directory(source_file)
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / f"MOUSER_{source_file.stem}.xlsx"
    copy2(bom_path, destination)
    return destination


def _find_downloads_directory(source_file: Path) -> Path:
    """Find redirected Downloads folders, including user profiles on D:."""
    for parent in source_file.resolve().parents:
        candidate = parent / "Downloads"
        if candidate.is_dir():
            return candidate
    return Path.home() / "Downloads"


def _write_main_workbook(
    path: Path,
    source_file: Path,
    components: Sequence[Component],
    boards: int,
    passive_extra: int,
    parser_warnings: Sequence[str],
    api_status: str,
) -> None:
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Summary"
    logical_bom = workbook.create_sheet("Mouser BOM")
    upload = workbook.create_sheet("Mouser Upload")
    all_components = workbook.create_sheet("Source Trace")

    verified = [component for component in components if component.status == "verified"]
    unresolved = [component for component in components if component.status == "unresolved"]
    excluded = [component for component in components if component.status == "excluded"]
    summary_rows = [
        ("Source workbook", source_file.name),
        ("PCB count", boards),
        ("Extra pieces per unique resistor/capacitor", passive_extra),
        ("Normalized component lines", len(components)),
        ("Verified Mouser lines", len(verified)),
        ("Unresolved lines", len(unresolved)),
        ("Excluded lines", len(excluded)),
        ("Mouser Search API", api_status),
        ("Quantity rule for resistors/capacitors", "quantity/PCB × PCBs + extra"),
        ("Quantity rule for all other parts", "quantity/PCB × PCBs"),
    ]
    summary.append(["Run Summary", "Value"])
    for key, value in summary_rows:
        summary.append([key, value])
    if excluded:
        summary.append([])
        summary.append(["Excluded source lines", "Component / reason"])
        for component in excluded:
            row_label = "Excel row" if len(component.source_rows) == 1 else "Excel rows"
            summary.append([
                f"{row_label} {component.source_rows_text}",
                f"{component.designators or component.display_name}: {component.reason}",
            ])
    if parser_warnings:
        summary.append([])
        summary.append(["Parser warnings", "Details"])
        for warning in parser_warnings:
            summary.append(["Warning", warning])
    _style_table(summary, freeze="A2", autofilter=False)

    logical_bom.append(LOGICAL_BOM_HEADERS)
    for component in components:
        logical_bom.append(_logical_bom_row(component))
        _style_component_row(logical_bom, component)
        link_cell = logical_bom.cell(logical_bom.max_row, 16)
        link_cell.hyperlink = (
            component.selected.product_url
            if component.selected and component.selected.product_url
            else manual_search_url(component)
        )
        link_cell.style = "Hyperlink"
    _style_table(logical_bom, freeze="A2")

    upload.append(["Mouser Part Number", "Quantity"])
    for component in verified:
        assert component.selected is not None
        upload.append([component.selected.mouser_part_number, component.order_quantity])
    _style_table(upload, freeze="A2")

    all_components.append(ALL_COMPONENT_HEADERS)
    for component in components:
        all_components.append(_component_row(component))
        _style_component_row(all_components, component)
        if component.selected and component.selected.product_url:
            url_cell = all_components.cell(all_components.max_row, 25)
            url_cell.hyperlink = component.selected.product_url
            url_cell.style = "Hyperlink"
        elif component.status == "unresolved":
            url_cell = all_components.cell(all_components.max_row, 25)
            url_cell.hyperlink = manual_search_url(component)
            url_cell.style = "Hyperlink"
    _style_table(all_components, freeze="A2")
    all_components.sheet_state = "hidden"
    # Put the ready-to-upload two-column BOM first so opening the workbook
    # immediately shows the sheet intended for Mouser import.
    workbook._sheets.insert(0, workbook._sheets.pop(workbook._sheets.index(upload)))
    workbook.active = 0
    _save(workbook, path)


def _write_unresolved_workbook(
    path: Path,
    source_file: Path,
    components: Sequence[Component],
) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Unresolved"
    sheet.append(UNRESOLVED_HEADERS)
    unresolved = [component for component in components if component.status == "unresolved"]
    for component in unresolved:
        row = _unresolved_row(component)
        sheet.append(row)
        search_cell = sheet.cell(sheet.max_row, 17)
        search_cell.hyperlink = manual_search_url(component)
        search_cell.style = "Hyperlink"
        for candidate_index in range(3):
            url_column = 23 + candidate_index * 6
            suggestion = component.suggestions[candidate_index] if candidate_index < len(component.suggestions) else None
            if suggestion and suggestion.product_url:
                cell = sheet.cell(sheet.max_row, url_column)
                cell.hyperlink = suggestion.product_url
                cell.style = "Hyperlink"
    _style_table(sheet, freeze="A2")

    info = workbook.create_sheet("Info", 0)
    info.append(["Unresolved Parts Report", "Value"])
    info.append(["Source workbook", source_file.name])
    info.append(["Unresolved component lines", len(unresolved)])
    info.append([
        "Purpose",
        "These parts were not included in the Mouser Upload sheet because identity or specifications could not be verified safely.",
    ])
    _style_table(info, freeze="A2", autofilter=False)
    _save(workbook, path)


def _write_unresolved_text(
    path: Path,
    source_file: Path,
    components: Sequence[Component],
) -> None:
    unresolved = [component for component in components if component.status == "unresolved"]
    lines = [
        f"Unresolved Mouser parts from {source_file.name}",
        f"Count: {len(unresolved)}",
        "",
    ]
    for component in unresolved:
        identifiers = ", ".join(component.identifier_hints) or "none"
        lines.extend([
            f"{component.designators}: {component.display_name}",
            f"  Required quantity: {component.requested_quantity}",
            f"  Value / footprint: {component.value or 'unknown'} / {component.footprint or 'unknown'}",
            f"  Source identifiers: {identifiers}",
            f"  Reason: {component.reason or 'No verified match'}",
            f"  Mouser search: {manual_search_url(component)}",
            "",
        ])
    try:
        path.write_text("\n".join(lines), encoding="utf-8")
    except PermissionError:
        raise PermissionError(
            f"Could not write {path.name}. Close it and run again."
        ) from None


def _component_row(component: Component) -> list[object]:
    product = component.selected
    selected_spec = _selected_spec(component)
    precision = component.precision or selected_spec.precision
    notes = list(component.warnings)
    if component.reason:
        notes.append(component.reason)
    return [
        component.status.upper(),
        component.component_type,
        component.designators,
        product.manufacturer if product else "",
        product.manufacturer_part_number if product else _best_source_identifier(component),
        "; ".join(component.identifier_hints),
        product.mouser_part_number if product else "",
        component.value,
        component.footprint,
        precision,
        component.voltage_v,
        component.power_w,
        component.current_a,
        component.dielectric,
        component.quantity_per_pcb,
        component.boards,
        component.extra,
        component.requested_quantity,
        component.order_quantity if component.status == "verified" else "",
        _display_stock(product),
        product.minimum_order_quantity if product else "",
        product.order_multiple if product else "",
        product.lifecycle_status if product else "",
        component.match_confidence,
        product.product_url if product else manual_search_url(component),
        component.source_rows_text,
        component.original_comment,
        component.original_description,
        component.original_footprint,
        component.original_library_reference,
        "; ".join(dict.fromkeys(note for note in notes if note)),
    ]


def _unresolved_row(component: Component) -> list[object]:
    row: list[object] = [
        component.component_type,
        component.designators,
        component.value,
        component.footprint,
        component.precision,
        component.voltage_v,
        component.power_w,
        component.current_a,
        component.requested_quantity,
        "; ".join(component.identifier_hints),
        component.original_comment,
        component.original_description,
        component.original_footprint,
        component.original_library_reference,
        component.source_rows_text,
        "; ".join(dict.fromkeys([*component.warnings, component.reason])),
        manual_search_url(component),
    ]
    for index in range(3):
        if index < len(component.suggestions):
            suggestion = component.suggestions[index]
            row.extend([
                suggestion.manufacturer_part_number,
                suggestion.mouser_part_number,
                suggestion.manufacturer,
                suggestion.stock,
                suggestion.reason,
                suggestion.product_url,
            ])
        else:
            row.extend(["", "", "", "", "", ""])
    return row


def _logical_bom_row(component: Component) -> list[object]:
    product = component.selected
    selected_spec = _selected_spec(component)
    notes = list(component.warnings)
    if component.reason:
        notes.append(component.reason)
    return [
        component.status.upper(),
        component.designators,
        product.manufacturer if product else "",
        product.manufacturer_part_number if product else _best_source_identifier(component),
        product.mouser_part_number if product else "",
        component.value,
        component.footprint,
        component.precision or selected_spec.precision,
        component.voltage_v,
        component.power_w,
        component.quantity_per_pcb,
        component.boards,
        component.extra,
        component.order_quantity if component.status == "verified" else component.requested_quantity,
        _display_stock(product),
        product.product_url if product else manual_search_url(component),
        "; ".join(dict.fromkeys(notes)),
    ]


def _best_source_identifier(component: Component) -> str:
    if component.source_mpn:
        return component.source_mpn
    if component.identifier_hints:
        return component.identifier_hints[0]
    return ""


def _display_stock(product):
    if not product or product.attributes.get("Local Library") == "true":
        return ""
    return product.stock


def _style_component_row(sheet: Worksheet, component: Component) -> None:
    critical_warning = any(
        warning.startswith((
            "Stock shortage:",
            "Lifecycle warning:",
            "Exact MPN retained despite",
            "Source MPN ",
        ))
        for warning in component.warnings
    )
    fill = {
        "verified": VERIFIED_WARNING_FILL if critical_warning else VERIFIED_FILL,
        "unresolved": UNRESOLVED_FILL,
        "excluded": EXCLUDED_FILL,
    }[component.status]
    for cell in sheet[sheet.max_row]:
        cell.fill = fill


def _selected_spec(component: Component):
    if not component.selected:
        return parse_spec_text("")
    product = component.selected
    text = " ".join(
        [product.category, product.description]
        + [f"{name}: {value}" for name, value in product.attributes.items()]
    )
    return parse_spec_text(text, component.component_type)


def _style_table(sheet: Worksheet, freeze: str, autofilter: bool = True) -> None:
    if sheet.max_row >= 1:
        for cell in sheet[1]:
            cell.fill = HEADER_FILL
            cell.font = HEADER_FONT
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        if autofilter:
            sheet.auto_filter.ref = sheet.dimensions
    sheet.freeze_panes = freeze
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    _fit_columns(sheet)


def _fit_columns(sheet: Worksheet) -> None:
    for column_index in range(1, sheet.max_column + 1):
        values = [str(sheet.cell(row, column_index).value or "") for row in range(1, sheet.max_row + 1)]
        width = min(max(max((len(value) for value in values), default=0) + 2, 10), 55)
        sheet.column_dimensions[get_column_letter(column_index)].width = width
    sheet.row_dimensions[1].height = 34


def _save(workbook: Workbook, path: Path) -> None:
    try:
        workbook.save(path)
    except PermissionError:
        raise PermissionError(
            f"Could not write {path.name}. Close the workbook in Excel and run again."
        ) from None
    finally:
        workbook.close()
