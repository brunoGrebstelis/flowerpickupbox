"""Convert a chaotic Altium BOM into supplier procurement reports."""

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
OUTPUT_DIR = PROJECT_DIR / "OUTPUT_BOM"
CACHE_PATH = OUTPUT_DIR / "CACHE" / "mouser_search_cache.json"
CREDENTIALS_PATH = PROJECT_DIR / "API" / "keys.json"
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
    from component_library import (
        apply_source_library_overrides,
        expand_project_library_components,
    )
    from api_credentials import load_credentials, save_mouser_key
    from comparison_writer import write_supplier_reports
    from mouser_search import (
        MouserSearchAuthenticationError,
        MouserSearchClient,
        MouserSearchError,
        resolve_components,
    )
    from quantity_calculator import prompt_nonnegative_int, prompt_positive_int
    from procurement import build_comparison_lines
    from wurth_client import configuration_status as wurth_configuration_status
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
        description="Compare Mouser/Wurth sourcing and create structured BOM reports."
    )
    parser.add_argument(
        "--bom",
        type=Path,
        help="optional explicit .xlsx file; otherwise use bom_current",
    )
    parser.add_argument(
        "--no-search",
        action="store_true",
        help="parse and write reports without calling supplier APIs",
    )
    return parser.parse_args()


def run() -> int:
    args = parse_args()
    print("Altium BOM -> Mouser/Wurth procurement comparison\n")
    supplier_mode = _prompt_supplier_mode()
    use_mouser = supplier_mode in {"mouser", "both"}
    use_wurth = supplier_mode in {"wurth", "both"}
    credentials = load_credentials(CREDENTIALS_PATH)
    source_file = _resolve_bom_path(args.bom)
    _, rows, parser_warnings = read_workbook(source_file)
    rows, library_warnings = apply_source_library_overrides(rows, source_file)
    parser_warnings.extend(library_warnings)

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
    components = expand_project_library_components(components, source_file)
    print(
        f"\nNormalized {len(rows)} source rows into {len(components)} logical component lines."
    )

    if args.no_search:
        client = None
        api_status = "Offline mode requested with --no-search"
        api_problem = "Online lookup was skipped; use the Mouser search link in the workbook."
        wurth_api_status = "Offline mode requested with --no-search"
    elif use_mouser:
        client, api_status, api_problem = _prompt_for_search_client()
        wurth_api_status = (
            wurth_configuration_status(credentials)
            if use_wurth else "Wurth was not selected for this run."
        )
        if use_wurth:
            print(f"Wurth API: {wurth_api_status}")
    else:
        client = None
        api_status = "Mouser was not selected for this run."
        api_problem = "Mouser lookup was not selected."
        wurth_api_status = wurth_configuration_status(credentials)
        print(f"Wurth API: {wurth_api_status}")

    try:
        resolve_components(components, client, api_problem)
    except KeyboardInterrupt:
        for component in components:
            if component.status == "unresolved" and not component.reason:
                component.reason = "Not processed because the run was interrupted."
        report_paths = _write_selected_reports(
            supplier_mode, source_file, components, boards, passive_extra,
            parser_warnings, "Search interrupted; partial results saved",
            wurth_api_status,
        )
        print("\nPartial reports saved:")
        _print_report_paths(report_paths)
        if "mouser" in report_paths:
            _copy_to_downloads_with_warning(report_paths["mouser"], source_file)
        raise
    except MouserSearchAuthenticationError as exc:
        api_problem = f"Search API authorization failed during processing: {exc}"
        api_status = api_problem
        print(f"WARNING: {api_problem}")
        for component in components:
            if component.status == "unresolved" and not component.reason:
                component.reason = api_problem

    report_paths = _write_selected_reports(
        supplier_mode, source_file, components, boards, passive_extra,
        parser_warnings, api_status, wurth_api_status,
    )
    counts = Counter(component.status for component in components)
    if use_mouser:
        print(
            "\nFinished: "
            f"verified {counts['verified']}, unresolved {counts['unresolved']}, "
            f"excluded {counts['excluded']}."
        )
    else:
        print(
            f"\nFinished Wurth report preparation: {len(components)} component lines, "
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
    _print_report_paths(report_paths)
    if "mouser" in report_paths:
        _copy_to_downloads_with_warning(report_paths["mouser"], source_file)
    return 0


def _prompt_supplier_mode(input_fn=input) -> str:
    print("Choose supplier processing mode:")
    print("  A) Mouser")
    print("  B) Wurth Elektronik")
    print("  C) Both (price and availability comparison)")
    while True:
        answer = input_fn("Selection [A/B/C]: ").strip().casefold()
        if answer in {"a", "m", "mouser"}:
            return "mouser"
        if answer in {"b", "w", "wurth", "wuerth"}:
            return "wurth"
        if answer in {"c", "both"}:
            return "both"
        print("Enter A for Mouser, B for Wurth Elektronik, or C for both.")


def _write_selected_reports(
    supplier_mode: str,
    source_file: Path,
    components,
    boards: int,
    passive_extra: int,
    parser_warnings,
    mouser_api_status: str,
    wurth_api_status: str,
) -> dict[str, Path]:
    paths: dict[str, Path] = {}
    if supplier_mode in {"mouser", "both"}:
        bom_path, unresolved_path = write_output_workbooks(
            OUTPUT_DIR, source_file, components, boards, passive_extra,
            parser_warnings, mouser_api_status,
        )
        paths["mouser"] = bom_path
        paths["unresolved"] = unresolved_path
    if supplier_mode in {"wurth", "both"}:
        comparison_path, wurth_path, wurth_text_path = write_supplier_reports(
            OUTPUT_DIR,
            source_file,
            build_comparison_lines(components, wurth_api_status),
            wurth_api_status,
            include_comparison=supplier_mode == "both",
        )
        if comparison_path is not None:
            paths["comparison"] = comparison_path
        paths["wurth"] = wurth_path
        paths["wurth_text"] = wurth_text_path
        paths["combined_wurth_text"] = OUTPUT_DIR / "TXT" / "WURTH.txt"
    return paths


def _print_report_paths(paths: dict[str, Path]) -> None:
    labels = {
        "mouser": "Mouser workbook",
        "unresolved": "Unresolved workbook",
        "comparison": "Supplier comparison",
        "wurth": "Wurth workbook",
        "wurth_text": "Wurth text report",
        "combined_wurth_text": "Combined Wurth text",
    }
    for key, path in paths.items():
        print(f"{labels[key]}: {path}")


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

    credentials = load_credentials(CREDENTIALS_PATH)
    stored_key = str(credentials.get("mouser_search_api_key", "")).strip()
    environment_key = os.environ.get("MOUSER_SEARCH_API_KEY", "").strip()
    first_attempt = True
    while True:
        if first_attempt and environment_key:
            search_key = environment_key
            print("Using MOUSER_SEARCH_API_KEY from the current process environment.")
        elif first_attempt and stored_key:
            search_key = stored_key
            print("Using the Mouser Search API key from API/keys.json.")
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
        if search_key != stored_key:
            try:
                save_mouser_key(CREDENTIALS_PATH, search_key)
                print("Saved the validated Mouser key in the Git-ignored API/keys.json file.")
            except OSError as exc:
                print(f"WARNING: Could not save the Mouser API key locally: {exc}")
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
