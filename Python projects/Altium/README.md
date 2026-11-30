# Altium BOM supplier comparison

This Python 3.12+ application reads a loosely structured Altium `.xlsx` BOM, normalizes its component data, searches Mouser, and prepares separate Mouser, Wurth Elektronik, unresolved, text, and supplier-comparison reports in `OUTPUT_BOM`.

It does not place orders. A supplier is marked ready for full dispatch only when current stock covers the complete rounded order quantity.

## Setup

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## Run

Place one or more `.xlsx` BOM files in `bom_current`, then run:

```powershell
python src/main.py
```

The local `.venv` is selected automatically. If several source workbooks exist, the program asks which one to use.

The program asks for:

1. Supplier mode: **A) Mouser**, **B) Wurth Elektronik**, or **C) Both**.
2. Number of PCBs being assembled.
3. Extra pieces per unique resistor/capacitor.
4. The Mouser **Search API** key when Mouser is selected and a key has not already been saved locally.

Mouser mode creates only Mouser and unresolved reports. Wurth mode skips the Mouser key and creates only Wurth reports. Both mode creates both supplier reports and the side-by-side comparison workbook.

Local credentials are read from `API/keys.json`. This file contains placeholders for both Mouser and Wurth credentials and is excluded from Git. A newly entered, validated Mouser Search key is saved there. Wurth credentials and URLs must come from the documentation supplied after Würth approves API access; the application deliberately does not guess or scrape an endpoint.

The extra quantity is applied once after equivalent resistors or capacitors are grouped. Other component types do not receive the extra quantity.

## Output

For each source workbook, the source filename is preserved in a separate output set. The structure is:

```text
OUTPUT_BOM/
├── MOUSER/MOUSER_<source>.xlsx
├── WURTH/WURTH_<source>.xlsx
├── UNRESOLVED/UNRESOLVED_<source>.xlsx
├── TXT/WURTH_<source>.txt
├── TXT/UNRESOLVED_<source>.txt
├── TXT/WURTH.txt
├── CACHE/mouser_search_cache.json
└── COMPARE_<source>.xlsx
```

`TXT/WURTH.txt` is rebuilt on every run from all `TXT/WURTH_*.txt` files, so it never accumulates duplicate appended sections.

### `OUTPUT_BOM/MOUSER/MOUSER_<source>.xlsx`

- `Mouser Upload`: opens first and contains the two columns ready for Mouser BOM import.
- `Mouser BOM`: the main concise review table containing manufacturer part number, value, footprint, precision/tolerance, calculated quantity, stock, and a Mouser product/search link.
- `Summary`: source, quantity rules, counts, parser warnings and API status.
- `Source Trace`: a hidden diagnostics sheet containing all original source fields and parser details. It can be unhidden in Excel if needed.

### `OUTPUT_BOM/UNRESOLVED/UNRESOLVED_<source>.xlsx`

Contains components that could not be verified safely, the reason, a direct Mouser search link, original source data, and up to three Mouser candidate suggestions when available.

`OUTPUT_BOM/TXT/UNRESOLVED_<source>.txt` contains the unresolved lines in a compact text format. The Wurth workbook and formatted text contain exact Wurth manufacturer parts only. `COMPARE_<source>.xlsx` compares the exact MPN, rounded quantities, price tier, stock and dispatch readiness side by side.

Prices are net supplier prices in their reported currency. VAT, freight and checkout-only charges are excluded.

## Matching policy

- Exact manufacturer part-number matches are included only when live stock covers the complete MOQ/order-multiple-adjusted quantity. Zero or insufficient stock remains unresolved, so the generated upload never intentionally creates a backorder.
- User-approved ambiguous parts and project-specific designator corrections can be stored in `component_library.json`. Library mappings establish identity only; live availability is still required. Offline runs leave them unresolved because stock cannot be verified.
- A resistor/capacitor MPN that explicitly conflicts with the first-field electrical value is not ordered; the program falls back to value/footprint/rating search instead.
- Missing resistor MPNs may be matched by exact resistance and footprint. Missing tolerance is not a rejection rule; 1% parts are preferred. For sub-ohm resistors with no power rating, a conventional rating for the package is used and recorded.
- Missing capacitor MPNs require exact capacitance and footprint. Missing tolerance is not a rejection rule. When voltage is missing, the recorded selection default is 50 V through 1 uF, 25 V through 10 uF, and 10 V above 10 uF.
- For unspecified capacitor dielectric, C0G/NP0 is preferred through 1 nF, X7R is generally preferred, and X5R is allowed for high-capacitance parts. Y5V is not selected automatically.
- Voltage and power/current ratings must meet or exceed requirements.
- Non-passive substitutions require an exact identifier. Generic headers without a part number remain unresolved without wasting parameter-search calls.
- `NC`, `NM`, `DNP`, `DNI`, test points and fiducials are excluded from order quantities but retained in `Source Trace`.
- When source fields contradict, the Altium `Comment` field (the first BOM field) wins and the conflict is recorded as a warning.
- Automatic substitutions must be active and sufficiently stocked. Exact lifecycle exceptions are clearly warned, but still require enough current stock. MOQ and order multiples are applied to the final Mouser order quantity.

Mouser search results are cached for six hours in `OUTPUT_BOM/CACHE/mouser_search_cache.json`. Credentials are stored only in the Git-ignored `API/keys.json`, never in reports or cache files. Ctrl+C saves partial reports, and the next run reuses cached searches.

## Offline normalization

To skip all supplier API calls:

```powershell
python src/main.py --no-search
```

An explicit source file may be selected with:

```powershell
python src/main.py --bom "C:\path\to\bom.xlsx"
```

API keys are never printed or written to a workbook. `API/keys.example.json` documents the supported fields without containing real secrets.

You can provide the Search API key through the current PowerShell process. After successful validation, the application also saves it to the Git-ignored local credential file:

```powershell
$env:MOUSER_SEARCH_API_KEY = Read-Host "Mouser Search API key" -MaskInput
python src/main.py
Remove-Item Env:MOUSER_SEARCH_API_KEY
```
