"""Write side-by-side supplier comparison and Wurth procurement reports."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from procurement import ComparisonLine, SupplierOffer


HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(color="FFFFFF", bold=True)

COMPARISON_HEADERS = [
    "Designators", "Manufacturer Part Number", "Required Quantity",
    "Mouser Part Number", "Mouser Order Qty", "Mouser Stock",
    "Mouser Availability", "Mouser Unit Price", "Mouser Total", "Currency",
    "Wurth Part Number", "Wurth Order Qty", "Wurth Current Stock",
    "Wurth Future Availability", "Wurth Availability", "Wurth Unit Price",
    "Wurth Total", "Currency", "Recommendation", "Source Excel Rows",
]

WURTH_HEADERS = [
    "Designators", "Wurth Part Number", "Required Quantity", "Order Quantity",
    "Current Stock", "Future Availability", "Availability", "Unit Price",
    "Total Price", "Currency", "MOQ", "Order Multiple", "Status", "Product URL",
]


def write_supplier_reports(
    output_dir: Path,
    source_file: Path,
    lines: Sequence[ComparisonLine],
    wurth_api_status: str,
    include_comparison: bool = True,
) -> tuple[Path | None, Path, Path]:
    output_name = _safe_name(source_file.stem)
    wurth_dir = output_dir / "WURTH"
    text_dir = output_dir / "TXT"
    wurth_dir.mkdir(parents=True, exist_ok=True)
    text_dir.mkdir(parents=True, exist_ok=True)

    comparison_path = output_dir / f"COMPARE_{output_name}.xlsx" if include_comparison else None
    wurth_path = wurth_dir / f"WURTH_{output_name}.xlsx"
    wurth_text_path = text_dir / f"WURTH_{output_name}.txt"
    if comparison_path is not None:
        _write_comparison_workbook(comparison_path, source_file, lines, wurth_api_status)
    _write_wurth_workbook(wurth_path, source_file, lines, wurth_api_status)
    _write_wurth_text(wurth_text_path, source_file, lines, wurth_api_status)
    _rebuild_combined_wurth_text(text_dir)
    return comparison_path, wurth_path, wurth_text_path


def _write_comparison_workbook(
    path: Path,
    source_file: Path,
    lines: Sequence[ComparisonLine],
    wurth_api_status: str,
) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Price Comparison"
    sheet.append(COMPARISON_HEADERS)
    for line in lines:
        mouser = line.mouser
        wurth = line.wurth
        sheet.append([
            line.component.designators,
            line.manufacturer_part_number,
            line.component.requested_quantity,
            _value(mouser, "supplier_part_number"),
            _value(mouser, "order_quantity"),
            _value(mouser, "stock"),
            _value(mouser, "availability"),
            _value(mouser, "unit_price"),
            _value(mouser, "total_price"),
            _value(mouser, "currency"),
            _value(wurth, "supplier_part_number"),
            _value(wurth, "order_quantity"),
            _value(wurth, "stock"),
            _value(wurth, "future_availability"),
            _value(wurth, "availability"),
            _value(wurth, "unit_price"),
            _value(wurth, "total_price"),
            _value(wurth, "currency"),
            line.recommendation,
            line.component.source_rows_text,
        ])
    info = workbook.create_sheet("Info", 0)
    info.append(["Supplier Comparison", "Value"])
    info.append(["Source workbook", source_file.name])
    info.append(["Wurth API", wurth_api_status])
    info.append(["Price basis", "Price tier at rounded order quantity; VAT and shipping excluded"])
    info.append(["Dispatch rule", "Ready only when one supplier reports enough current stock for the full quantity"])
    _style(info, False)
    _style(sheet, True)
    workbook.active = workbook.sheetnames.index("Price Comparison")
    _save(workbook, path)


def _write_wurth_workbook(
    path: Path,
    source_file: Path,
    lines: Sequence[ComparisonLine],
    wurth_api_status: str,
) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Wurth BOM"
    sheet.append(WURTH_HEADERS)
    for line in lines:
        if not line.wurth:
            continue
        offer = line.wurth
        sheet.append([
            line.component.designators, offer.supplier_part_number,
            offer.requested_quantity, offer.order_quantity, offer.stock,
            offer.future_availability, offer.availability, offer.unit_price,
            offer.total_price, offer.currency, offer.minimum_order_quantity,
            offer.order_multiple, offer.status, offer.product_url,
        ])
        if offer.product_url:
            sheet.cell(sheet.max_row, 14).hyperlink = offer.product_url
            sheet.cell(sheet.max_row, 14).style = "Hyperlink"
    info = workbook.create_sheet("Info", 0)
    info.append(["Wurth Procurement Report", "Value"])
    info.append(["Source workbook", source_file.name])
    info.append(["API status", wurth_api_status])
    _style(info, False)
    _style(sheet, True)
    workbook.active = workbook.sheetnames.index("Wurth BOM")
    _save(workbook, path)


def _write_wurth_text(
    path: Path,
    source_file: Path,
    lines: Sequence[ComparisonLine],
    wurth_api_status: str,
) -> None:
    wurth_lines = [line for line in lines if line.wurth]
    content = [
        "WURTH ELEKTRONIK PROCUREMENT REPORT",
        "=" * 72,
        f"Source BOM : {source_file.name}",
        f"API status : {wurth_api_status}",
        f"Part count : {len(wurth_lines)}",
        "Price basis: EUR net; VAT and shipping excluded",
        "=" * 72,
        "",
    ]
    if not wurth_lines:
        content.extend(["No exact Wurth Elektronik manufacturer parts were identified.", ""])
    for line in wurth_lines:
        offer = line.wurth
        assert offer is not None
        content.extend([
            f"[{line.component.designators or 'NO DESIGNATOR'}] {offer.supplier_part_number}",
            f"  Required / order quantity : {offer.requested_quantity} / {offer.order_quantity}",
            f"  Availability              : {offer.availability}",
            f"  Current stock             : {_text(offer.stock)}",
            f"  Future availability       : {offer.future_availability or 'Not supplied'}",
            f"  Unit / total price        : {_money(offer.unit_price, offer.currency)} / {_money(offer.total_price, offer.currency)}",
            f"  MOQ / order multiple      : {offer.minimum_order_quantity} / {offer.order_multiple}",
            f"  Status                    : {offer.status}",
            f"  Product                   : {offer.product_url or 'Not supplied'}",
            "-" * 72,
        ])
    path.write_text("\n".join(content).rstrip() + "\n", encoding="utf-8")


def _rebuild_combined_wurth_text(text_dir: Path) -> None:
    reports = sorted(
        path for path in text_dir.glob("WURTH_*.txt")
        if path.name.casefold() != "wurth.txt"
    )
    blocks = [
        "COMBINED WURTH ELEKTRONIK PROCUREMENT REPORTS",
        "=" * 72,
        f"Included reports: {len(reports)}",
        "This file is rebuilt from all WURTH_*.txt reports on every run.",
        "=" * 72,
        "",
    ]
    for report in reports:
        blocks.extend([
            f"BEGIN {report.name}",
            "#" * 72,
            report.read_text(encoding="utf-8").rstrip(),
            "#" * 72,
            f"END {report.name}",
            "",
        ])
    (text_dir / "WURTH.txt").write_text("\n".join(blocks).rstrip() + "\n", encoding="utf-8")


def _value(offer: SupplierOffer | None, field: str):
    if offer is None:
        return ""
    value = getattr(offer, field)
    return "" if value is None else value


def _money(value: float | None, currency: str) -> str:
    return "Not supplied" if value is None else f"{value:.6g} {currency}"


def _text(value: object | None) -> str:
    return "Not supplied" if value is None else str(value)


def _safe_name(value: str) -> str:
    return "".join("_" if character in '<>:"/\\|?*' else character for character in value) or "BOM"


def _style(sheet, autofilter: bool) -> None:
    for cell in sheet[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    if autofilter:
        sheet.auto_filter.ref = sheet.dimensions
    sheet.freeze_panes = "A2"
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    for index in range(1, sheet.max_column + 1):
        values = [str(sheet.cell(row, index).value or "") for row in range(1, sheet.max_row + 1)]
        sheet.column_dimensions[get_column_letter(index)].width = min(max(max(map(len, values), default=0) + 2, 10), 55)


def _save(workbook: Workbook, path: Path) -> None:
    try:
        workbook.save(path)
    except PermissionError:
        raise PermissionError(f"Could not write {path.name}. Close it and run again.") from None
    finally:
        workbook.close()
