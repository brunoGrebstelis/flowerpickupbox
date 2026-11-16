# Altium BOM to structured Mouser workbooks

This Python 3.12+ application reads a loosely structured Altium `.xlsx` BOM, normalizes its component data, searches Mouser when a Search API key is available, and writes two reviewed Excel workbooks into `MOUSER_BOM`.

It does not automate a browser, modify a cart, place an order, or use the Mouser Cart/Order APIs.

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

1. Number of PCBs being assembled.
2. Extra pieces per unique resistor/capacitor.
3. The Mouser **Search API** key, using hidden input. This is the separate key sent by email after [Search API registration](https://www.mouser.de/api-search/), not the key displayed for Cart/Order in `My Account > Manage APIs`. Leave it blank to create normalized workbooks with clickable manual Mouser searches.

The extra quantity is applied once after equivalent resistors or capacitors are grouped. Other component types do not receive the extra quantity.

## Output

For each source workbook, the source filename is preserved in a separate output set. For example, `RPi5PoEkE.xlsx` creates the following files without overwriting reports belonging to a differently named BOM.

### `MOUSER_BOM/MOUSER_RPi5PoEkE.xlsx`

- `Mouser Upload`: opens first and contains the two columns ready for Mouser BOM import.
- `Mouser BOM`: the main concise review table containing manufacturer part number, value, footprint, precision/tolerance, calculated quantity, stock, and a Mouser product/search link.
- `Summary`: source, quantity rules, counts, parser warnings and API status.
- `Source Trace`: a hidden diagnostics sheet containing all original source fields and parser details. It can be unhidden in Excel if needed.

### `MOUSER_BOM/MOUSER_RPi5PoEkE_unresolved.xlsx`

Contains components that could not be verified safely, the reason, a direct Mouser search link, original source data, and up to three Mouser candidate suggestions when available.

`MOUSER_BOM/MOUSER_RPi5PoEkE_unresolved.txt` contains the unresolved lines in a compact text format.

## Matching policy

- Exact manufacturer part-number matches with positive stock are included in the resolved workbook. EOL status, specification discrepancies, and insufficient stock for the full requested quantity are retained as prominent warnings. Zero-stock exact parts remain unresolved.
- User-approved ambiguous parts can be stored in `component_library.json`. These mappings are applied before online search and are included in the Mouser upload sheet even when live stock data is unavailable.
- A resistor/capacitor MPN that explicitly conflicts with the first-field electrical value is not ordered; the program falls back to value/footprint/rating search instead.
- Missing resistor MPNs may be matched by exact resistance and footprint. Missing tolerance is not a rejection rule; 1% parts are preferred. For sub-ohm resistors with no power rating, a conventional rating for the package is used and recorded.
- Missing capacitor MPNs require exact capacitance and footprint. Missing tolerance is not a rejection rule. When voltage is missing, the recorded selection default is 50 V through 1 uF, 25 V through 10 uF, and 10 V above 10 uF.
- For unspecified capacitor dielectric, C0G/NP0 is preferred through 1 nF, X7R is generally preferred, and X5R is allowed for high-capacitance parts. Y5V is not selected automatically.
- Voltage and power/current ratings must meet or exceed requirements.
- Non-passive substitutions require an exact identifier. Generic headers without a part number remain unresolved without wasting parameter-search calls.
- `NC`, `NM`, `DNP`, `DNI`, test points and fiducials are excluded from order quantities but retained in `Source Trace`.
- When source fields contradict, the Altium `Comment` field (the first BOM field) wins and the conflict is recorded as a warning.
- Only active, sufficiently stocked products are accepted. MOQ and order multiples are applied to the final Mouser order quantity.

Search results are cached for six hours in `MOUSER_BOM/mouser_search_cache.json`. It contains public product data only, never the API key. Ctrl+C saves partial workbooks, and the next run reuses cached searches.

## Offline normalization

To skip Mouser completely:

```powershell
python src/main.py --no-search
```

An explicit source file may be selected with:

```powershell
python src/main.py --bom "C:\path\to\bom.xlsx"
```

API keys are kept only in process memory and are never printed or written to a workbook.

You can optionally provide the Search API key only for the lifetime of the current PowerShell process:

```powershell
$env:MOUSER_SEARCH_API_KEY = Read-Host "Mouser Search API key" -MaskInput
python src/main.py
Remove-Item Env:MOUSER_SEARCH_API_KEY
```
