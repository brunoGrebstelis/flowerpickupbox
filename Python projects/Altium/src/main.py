"""Convert a chaotic Altium BOM into structured Mouser Excel workbooks."""

from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path


SRC_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SRC_DIR.parent
BOM_DIR = PROJECT_DIR / "bom_current"
OUTPUT_DIR = PROJECT_DIR / "MOUSER_BOM"
CACHE_PATH = OUTPUT_DIR / "mouser_search_cache.json"
SEARCH_API_SIGNUP_URL = "https://www.mouser.de/api-search/"


def _restart_in_local_venv() -> None:
    candidates = (
        PROJECT_DIR / ".venv" / "Scripts" / "python.exe",
        PROJECT_DIR / ".venv" / "bin" / "python",
    )
    current = Path(sys.executable).resolve()
    for candidate in candidates:
        if candidate.is_file() and candidate.resolve() != current:
            completed = subprocess.run(
                [str(candidate), str(Path(__file__).resolve()), *sys.argv[1:]],
                check=False,
            )
            raise SystemExit(completed.returncode)


_restart_in_local_venv()

try:
    from bom_reader import (
        choose_bom_file,
        detect_quantity_basis,
        find_bom_files,
        normalize_quantities,
        read_workbook,
    )
    from component_parser import parse_and_group_components
    from mouser_search import (
        MouserSearchAuthenticationError,
        MouserSearchClient,
        MouserSearchError,
        resolve_components,
    )
    from quantity_calculator import prompt_nonnegative_int, prompt_positive_int
    from xlsx_writer import copy_bom_to_downloads, write_output_workbooks
except ModuleNotFoundError as exc:
    if exc.name == "openpyxl":
        print(
            "Missing dependency 'openpyxl'. Run: python -m pip install -r requirements.txt",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    raise


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create structured Mouser BOM and unresolved-parts Excel workbooks."
    )
    parser.add_argument(
        "--bom",
        type=Path,
        help="optional explicit .xlsx file; otherwise use bom_current",
    )
    parser.add_argument(
        "--no-search",
        action="store_true",
        help="parse and write workbooks without calling the Mouser Search API",
    )
    return parser.parse_args()


def run() -> int:
    args = parse_args()
    print("Altium BOM -> structured Mouser workbooks\n")
    source_file = _resolve_bom_path(args.bom)
    _, rows, parser_warnings = read_workbook(source_file)

    detection = detect_quantity_basis(rows)
    if detection.basis:
        basis = detection.basis
        multiplier = detection.multiplier or 1
        print(f"Quantity format detected automatically: {detection.explanation}.")
    else:
        print(f"Quantity format needs clarification: {detection.explanation}.")
        basis, multiplier = _prompt_quantity_basis()
    rows, quantity_warnings = normalize_quantities(rows, basis, multiplier)
    parser_warnings.extend(quantity_warnings)

    boards = prompt_positive_int("How many PCBs are you assembling? ")
    passive_extra = prompt_nonnegative_int(
        "How many extra pieces of each unique resistor/capacitor should be ordered? "
    )
    components = parse_and_group_components(rows, boards, passive_extra)
    print(
        f"\nNormalized {len(rows)} source rows into {len(components)} logical component lines."
    )

    if args.no_search:
        client = None
        api_status = "Offline mode requested with --no-search"
        api_problem = "Online lookup was skipped; use the Mouser search link in the workbook."
    else:
        client, api_status, api_problem = _prompt_for_search_client()

    try:
        resolve_components(components, client, api_problem)
    except KeyboardInterrupt:
        for component in components:
            if component.status == "unresolved" and not component.reason:
                component.reason = "Not processed because the run was interrupted."
        bom_path, unresolved_path = write_output_workbooks(
            OUTPUT_DIR,
            source_file,
            components,
            boards,
            passive_extra,
            parser_warnings,
            "Search interrupted; partial results saved",
        )
        print(f"\nPartial results saved: {bom_path}")
        print(f"Partial unresolved report: {unresolved_path}")
        _copy_to_downloads_with_warning(bom_path, source_file)
        raise
    except MouserSearchAuthenticationError as exc:
        api_problem = f"Search API authorization failed during processing: {exc}"
        api_status = api_problem
        print(f"WARNING: {api_problem}")
        for component in components:
            if component.status == "unresolved" and not component.reason:
                component.reason = api_problem

    bom_path, unresolved_path = write_output_workbooks(
        OUTPUT_DIR,
        source_file,
        components,
        boards,
        passive_extra,
        parser_warnings,
        api_status,
    )
    counts = Counter(component.status for component in components)
    print(
        "\nFinished: "
        f"verified {counts['verified']}, unresolved {counts['unresolved']}, "
        f"excluded {counts['excluded']}."
    )
    excluded_components = [
        component for component in components if component.status == "excluded"
    ]
    if excluded_components:
        print("Excluded source lines:")
        for component in excluded_components:
            row_label = "Excel row" if len(component.source_rows) == 1 else "Excel rows"
            print(
                f"  - {row_label} {component.source_rows_text}: "
                f"{component.designators or component.display_name} — {component.reason}"
            )
    print(f"Structured BOM: {bom_path}")
    print(f"Unresolved parts: {unresolved_path}")
    _copy_to_downloads_with_warning(bom_path, source_file)
    return 0


def _copy_to_downloads_with_warning(bom_path: Path, source_file: Path) -> None:
    try:
        destination = copy_bom_to_downloads(bom_path, source_file)
    except OSError as exc:
        print(f"WARNING: Could not copy the BOM to Downloads: {exc}")
        return
    print(f"Downloads copy: {destination}")


def _resolve_bom_path(argument: Path | None) -> Path:
    if argument is None:
        return choose_bom_file(find_bom_files(BOM_DIR))
    path = argument.expanduser().resolve()
    if path.suffix.casefold() != ".xlsx" or not path.is_file():
        raise FileNotFoundError(f"BOM is not an existing .xlsx file: {path}")
    return path


def _prompt_quantity_basis() -> tuple[str, int]:
    while True:
        answer = input(
            "Are quantities [P]er PCB or [T]otals already multiplied by Altium Production Quantity? "
        ).strip().casefold()
        if answer in {"p", "per", "per pcb", "per board"}:
            return "per_board", 1
        if answer in {"t", "total", "totals", "production"}:
            multiplier = prompt_positive_int(
                "What Altium Production Quantity was used? "
            )
            return "production_total", multiplier
        print("Enter P for per-PCB quantities or T for production totals.")


def _prompt_for_search_client() -> tuple[MouserSearchClient | None, str, str]:
    """Return a verified Search client or an explicitly chosen offline mode."""
    print(
        "\nMouser product lookup needs the separate Search API key emailed after "
        "Search API registration."
    )
    print("The key shown under My Account > Manage APIs is for Cart/Order and will not work here.")
    print(f"Search API registration: {SEARCH_API_SIGNUP_URL}")

    environment_key = os.environ.get("MOUSER_SEARCH_API_KEY", "").strip()
    first_attempt = True
    while True:
        if first_attempt and environment_key:
            search_key = environment_key
            print("Using MOUSER_SEARCH_API_KEY from the current process environment.")
        else:
            search_key = getpass.getpass(
                "Search API key from Mouser's email (hidden; Enter for offline workbook): "
            ).strip()
        first_attempt = False

        if not search_key:
            return (
                None,
                "Offline mode: no Search API key supplied",
                "Online lookup was skipped; use the Mouser search link in the workbook.",
            )

        candidate = MouserSearchClient(search_key, cache_path=CACHE_PATH)
        print("Validating Search API access...")
        try:
            candidate.validate()
        except MouserSearchAuthenticationError as exc:
            print(f"\nMouser rejected this as a Search API key: {exc}")
            print("It is usually the Cart/Order key, or Search API email verification is incomplete.")
            print(f"Register/verify Search API access here: {SEARCH_API_SIGNUP_URL}")
            action = _prompt_search_failure_action()
            if action == "retry":
                continue
            if action == "offline":
                return (
                    None,
                    "Offline mode: supplied key was not a valid Search API key",
                    "Online lookup was skipped; use the Mouser search link in the workbook.",
                )
            raise KeyboardInterrupt
        except MouserSearchError as exc:
            print(f"\nMouser Search API could not be reached: {exc}")
            action = _prompt_search_failure_action()
            if action == "retry":
                continue
            if action == "offline":
                return (
                    None,
                    f"Offline mode: Search API unavailable ({exc})",
                    "Online lookup was skipped; use the Mouser search link in the workbook.",
                )
            raise KeyboardInterrupt
        print("Search API access verified.")
        return candidate, "Search API access verified", ""


def _prompt_search_failure_action() -> str:
    while True:
        answer = input(
            "Choose [R]etry with a Search API key, [O]ffline workbook with search links, "
            "or [Q]uit: "
        ).strip().casefold()
        if answer in {"r", "retry"}:
            return "retry"
        if answer in {"o", "offline"}:
            return "offline"
        if answer in {"q", "quit", "cancel"}:
            return "quit"
        print("Enter R, O, or Q.")


def main() -> None:
    try:
        raise SystemExit(run())
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        raise SystemExit(130)
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
