"""Discover and read loosely structured Altium Excel BOM exports."""

from __future__ import annotations

import math
import re
from io import BytesIO
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from models import QuantityDetection, RawBomRow


InputFn = Callable[[str], str]
PrintFn = Callable[[str], None]

ALIASES: dict[str, tuple[str, ...]] = {
    "quantity": ("quantity", "qty", "bom quantity", "production quantity"),
    "designators": (
        "designator", "designators", "reference", "references", "reference designator",
        "reference designators", "refdes",
    ),
    "comment": ("comment", "value", "component value", "name"),
    "description": ("description", "component description"),
    "footprint": ("footprint", "pcb footprint", "pattern"),
    "library_reference": ("libref", "library reference", "library ref"),
    "manufacturer_part_number": (
        "manufacturer part number", "manufacturer part no", "manufacturer part #",
        "manufacturer pn", "manufacturer p/n", "mfr part number", "mfr part no",
        "mfr pn", "mpn",
    ),
}


@dataclass(slots=True)
class WorkbookLayout:
    sheet_name: str
    header_row: int
    headers: list[str]
    columns: dict[str, int | None]


def find_bom_files(folder: Path) -> list[Path]:
    return sorted(
        (path for path in folder.glob("*.xlsx") if not path.name.startswith("~$")),
        key=lambda path: path.name.casefold(),
    )


def choose_bom_file(
    files: Sequence[Path],
    input_fn: InputFn = input,
    print_fn: PrintFn = print,
) -> Path:
    if not files:
        raise FileNotFoundError("No .xlsx BOM was found in bom_current.")
    if len(files) == 1:
        print_fn(f"Using BOM: {files[0].name}")
        return files[0]
    print_fn("Multiple Excel BOMs were found:")
    for index, path in enumerate(files, start=1):
        print_fn(f"  {index}. {path.name}")
    selected = _prompt_index("Choose a BOM", len(files), input_fn, print_fn)
    return files[selected - 1]


def read_workbook(
    path: Path,
    input_fn: InputFn = input,
    print_fn: PrintFn = print,
) -> tuple[WorkbookLayout, list[RawBomRow], list[str]]:
    workbook, style_warnings = _load_workbook(path)
    warnings: list[str] = list(style_warnings)
    try:
        candidates: list[tuple[Worksheet, int, list[str], int]] = []
        for sheet in workbook.worksheets:
            candidate = _find_header_row(sheet)
            if candidate:
                row_number, headers, score = candidate
                candidates.append((sheet, row_number, headers, score))
        if not candidates:
            raise ValueError("No worksheet containing recognizable BOM headers was found.")
        best_score = max(candidate[3] for candidate in candidates)
        best = [candidate for candidate in candidates if candidate[3] == best_score]
        if len(best) > 1:
            print_fn("Several worksheets look like BOM tables:")
            for index, (sheet, row, headers, _) in enumerate(best, start=1):
                print_fn(f"  {index}. {sheet.title!r}, header row {row}: {_header_preview(headers)}")
            selected = _prompt_index("Choose a worksheet", len(best), input_fn, print_fn)
            sheet, header_row, headers, _ = best[selected - 1]
        else:
            sheet, header_row, headers, _ = best[0]

        columns = {
            name: _single_matching_column(headers, aliases)
            for name, aliases in ALIASES.items()
        }
        if columns["quantity"] is None:
            raise ValueError("A quantity column could not be identified.")
        layout = WorkbookLayout(sheet.title, header_row, headers, columns)
        rows: list[RawBomRow] = []
        for excel_row, values in enumerate(
            sheet.iter_rows(min_row=header_row + 1, values_only=True),
            start=header_row + 1,
        ):
            if not any(value not in (None, "") for value in values):
                continue
            raw_quantity = _value_at(values, columns["quantity"])
            try:
                quantity = _parse_quantity(raw_quantity)
            except ValueError as exc:
                warnings.append(f"Row {excel_row}: {exc}")
                continue
            rows.append(
                RawBomRow(
                    excel_row=excel_row,
                    quantity=quantity,
                    designators=_value_at(values, columns["designators"]),
                    comment=_value_at(values, columns["comment"]),
                    description=_value_at(values, columns["description"]),
                    footprint=_value_at(values, columns["footprint"]),
                    library_reference=_value_at(values, columns["library_reference"]),
                    manufacturer_part_number=_value_at(
                        values, columns["manufacturer_part_number"]
                    ),
                )
            )
        if not rows:
            raise ValueError("The selected worksheet contains no valid component rows.")
        print_fn(
            f"Detected worksheet {sheet.title!r}, header row {header_row}; "
            f"read {len(rows)} component rows."
        )
        return layout, rows, warnings
    finally:
        workbook.close()


def _load_workbook(path: Path):
    """Load a BOM, repairing known non-standard Excel style attributes in memory."""
    try:
        with ZipFile(path, "r") as source:
            styles = source.read("xl/styles.xml")
    except BadZipFile:
        raise ValueError(f"{path.name} is not a valid Excel .xlsx file.") from None
    except KeyError:
        return load_workbook(path, read_only=True, data_only=True), []

    if not re.search(rb"\s(?:xfid|xxid)\s*=", styles):
        return load_workbook(path, read_only=True, data_only=True), []

    repaired_bytes, repair_count = _repair_style_attributes(path)
    if repair_count == 0:
        raise ValueError(
            f"{path.name} contains unsupported Excel style metadata and could not be repaired."
        ) from None
    workbook = load_workbook(repaired_bytes, read_only=True, data_only=True)
    warning = (
        f"Input workbook contained {repair_count} malformed Excel style attribute(s); "
        "they were repaired in memory and the original file was not changed."
    )
    return workbook, [warning]


def _repair_style_attributes(path: Path) -> tuple[BytesIO, int]:
    output = BytesIO()
    repair_count = 0
    with ZipFile(path, "r") as source, ZipFile(output, "w", ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "xl/styles.xml":
                data, repair_count = _repair_style_tags(data)
            target.writestr(info, data)
    output.seek(0)
    return output, repair_count


def _repair_style_tags(styles: bytes) -> tuple[bytes, int]:
    invalid_attribute = re.compile(
        rb"\s+(?:xfid|xxid)\s*=\s*(?:\"[^\"]*\"|'[^']*')"
    )
    repair_count = 0

    def repair_tag(match: re.Match[bytes]) -> bytes:
        nonlocal repair_count
        tag = match.group(0)
        invalid = list(invalid_attribute.finditer(tag))
        if not invalid:
            return tag
        repair_count += len(invalid)
        has_valid_xf_id = re.search(rb"\sxfId\s*=", tag) is not None
        first = True

        def repair_attribute(attribute_match: re.Match[bytes]) -> bytes:
            nonlocal first
            attribute = attribute_match.group(0)
            if has_valid_xf_id or not first:
                return b""
            first = False
            return re.sub(rb"(?:xfid|xxid)", b"xfId", attribute, count=1)

        return invalid_attribute.sub(repair_attribute, tag)

    repaired = re.sub(rb"<[^<>]+>", repair_tag, styles)
    return repaired, repair_count


def detect_quantity_basis(rows: Sequence[RawBomRow]) -> QuantityDetection:
    ratios: list[int] = []
    for row in rows:
        designator_count = count_designators(row.designators)
        if designator_count <= 0:
            continue
        if row.quantity % designator_count:
            return QuantityDetection(
                None,
                None,
                f"row {row.excel_row} quantity {row.quantity} is not divisible by "
                f"its {designator_count} designators",
            )
        ratios.append(row.quantity // designator_count)
    if len(ratios) < max(2, math.ceil(len(rows) * 0.5)):
        return QuantityDetection(None, None, "too few rows could be checked against designators")
    unique = set(ratios)
    if unique == {1}:
        return QuantityDetection("per_board", 1, "quantities match designator counts")
    if len(unique) == 1:
        multiplier = ratios[0]
        return QuantityDetection(
            "production_total",
            multiplier,
            f"quantities are consistently {multiplier}x designator counts",
        )
    return QuantityDetection(None, None, "quantity/designator ratios are inconsistent")


def normalize_quantities(
    rows: Sequence[RawBomRow],
    basis: str,
    multiplier: int,
) -> tuple[list[RawBomRow], list[str]]:
    if basis == "per_board":
        return list(rows), []
    normalized: list[RawBomRow] = []
    warnings: list[str] = []
    for row in rows:
        if multiplier <= 0 or row.quantity % multiplier:
            warnings.append(
                f"Row {row.excel_row}: quantity {row.quantity} cannot be divided by "
                f"Production Quantity {multiplier}."
            )
            continue
        normalized.append(
            RawBomRow(
                excel_row=row.excel_row,
                quantity=row.quantity // multiplier,
                designators=row.designators,
                comment=row.comment,
                description=row.description,
                footprint=row.footprint,
                library_reference=row.library_reference,
                manufacturer_part_number=row.manufacturer_part_number,
            )
        )
    return normalized, warnings


def count_designators(value: str) -> int:
    tokens = [token for token in re.split(r"[,;\s]+", value.strip()) if token]
    count = 0
    for token in tokens:
        match = re.fullmatch(r"([A-Za-z]+)(\d+)-([A-Za-z]*)(\d+)", token)
        if match and (not match.group(3) or match.group(1).casefold() == match.group(3).casefold()):
            count += abs(int(match.group(4)) - int(match.group(2))) + 1
        elif re.search(r"\d", token):
            count += 1
    return count


def _find_header_row(sheet: Worksheet) -> tuple[int, list[str], int] | None:
    best: tuple[int, list[str], int] | None = None
    for row_number, values in enumerate(
        sheet.iter_rows(min_row=1, max_row=min(sheet.max_row or 1, 50), values_only=True),
        start=1,
    ):
        headers = [_clean(value) for value in values]
        score = 0
        for name, aliases in ALIASES.items():
            if _single_matching_column(headers, aliases) is not None:
                score += 5 if name == "quantity" else 2
        if score >= 7 and (best is None or score > best[2]):
            best = (row_number, headers, score)
    return best


def _single_matching_column(headers: Sequence[str], aliases: Iterable[str]) -> int | None:
    normalized = [_normalize_header(header) for header in headers]
    alias_set = {_normalize_header(alias) for alias in aliases}
    exact = [index for index, header in enumerate(normalized) if header in alias_set]
    if exact:
        return exact[0]
    contains = [
        index
        for index, header in enumerate(normalized)
        if header and any(alias in header for alias in alias_set)
    ]
    return contains[0] if contains else None


def _parse_quantity(value: str) -> int:
    text = value.strip()
    if not text:
        raise ValueError("quantity is blank")
    try:
        number = float(text.replace(",", "."))
    except ValueError:
        raise ValueError(f"quantity {text!r} is not numeric") from None
    if not number.is_integer() or number <= 0:
        raise ValueError(f"quantity {text!r} must be a positive whole number")
    return int(number)


def _value_at(values: Sequence[object], index: int | None) -> str:
    if index is None or index >= len(values):
        return ""
    return _clean(values[index])


def _clean(value: object) -> str:
    return "" if value is None else " ".join(str(value).strip().split())


def _normalize_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def _header_preview(headers: Sequence[str]) -> str:
    return ", ".join(
        f"{index + 1}:{header}" for index, header in enumerate(headers) if header
    )[:500]


def _prompt_index(prompt: str, maximum: int, input_fn: InputFn, print_fn: PrintFn) -> int:
    while True:
        answer = input_fn(f"{prompt} [1-{maximum}]: ").strip()
        if answer.isdigit() and 1 <= int(answer) <= maximum:
            return int(answer)
        print_fn(f"Enter a number from 1 to {maximum}.")
