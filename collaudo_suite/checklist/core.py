from __future__ import annotations

import calendar
import random
import re
import sys
import threading
import urllib.parse
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

try:
    import defusedxml.ElementTree as ET  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover
    import xml.etree.ElementTree as ET

CHECKBOX_CHARS = ("☐", "□", "☑", "☒", "✓", "✔")
BULLET_PREFIXES = ("·", "•", "-", "–", "—", "*", "")
WHITESPACE_RE = re.compile(r"\s+")
TICKET_BASE_URL = "https://jarvis.breton.it/UI/#/ticketing/ticket/Ticket_"


@dataclass(frozen=True)
class ChecklistItem:
    text: str
    source: str
    kind: str  # "MAP", "ANALYZER" o "SICUREZZA"
    ticket_number: str = ""
    ticket_url: str = ""
    structured: Mapping[str, Any] | None = None
    risk_bucket: str = ""
    validation_status: str = ""
    origin_kind: str = ""


@dataclass(frozen=True)
class ChecklistRecord:
    text: str
    source: str
    kind: str  # "MAP", "ANALYZER" o "SICUREZZA"
    result: str = ""  # "Pass", "No pass" or ""
    note: str = ""
    ticket_number: str = ""
    ticket_url: str = ""
    structured: Mapping[str, Any] | None = None
    risk_bucket: str = ""
    validation_status: str = ""
    origin_kind: str = ""


def clean_text(text: str) -> str:
    """Normalize spreadsheet cell text into a readable checklist row."""
    text = str(text).replace("\xa0", " ").replace("\u200b", " ")
    text = text.replace("\r", "\n")
    for char in CHECKBOX_CHARS:
        text = text.replace(char, " ")
    text = text.strip()
    while text.startswith(BULLET_PREFIXES):
        text = text[1:].strip()
    text = WHITESPACE_RE.sub(" ", text)
    return text.strip(" \t-–—")


def _norm_key(text: str) -> str:
    return re.sub(r"\W+", "", text.casefold())


def _map_status_is_rejected(value: object) -> bool:
    """Return True for MAP states that must never enter the checklist."""
    if isinstance(value, dict):
        return any(_map_status_is_rejected(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(_map_status_is_rejected(item) for item in value)
    text = str(value or "").strip().casefold()
    if not text:
        return False
    if re.search(r"\bnon\s+(rifiutat\w*|reject\w*)", text):
        return False
    return bool(re.search(r"(?:^|[\s:_/\\-])(rifiutat\w*|reject\w*|declin\w*|refus\w*|denied\w*)", text))


def _resource_path(package: str, *parts: str) -> Path:
    """Return a bundled resource path in source and PyInstaller builds."""
    relative_package = Path(*package.split("."))
    relative_resource = relative_package.joinpath(*parts)

    candidates: list[Path] = []

    if package == "collaudo_suite.checklist.data":
        candidates.append(Path(__file__).resolve().parent / "data" / Path(*parts))

    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        candidates.append(Path(bundle_root) / relative_resource)

    executable_dir = Path(sys.executable).resolve().parent
    candidates.extend(
        [
            executable_dir / relative_resource,
            executable_dir / "_internal" / relative_resource,
        ]
    )

    for candidate in candidates:
        if candidate.exists():
            return candidate

    if candidates:
        return candidates[0]
    return Path(*parts)


def get_default_map_xlsx_path() -> Path:
    """Restituisce il percorso atteso del file MAP riepilogativo interno."""
    return _resource_path("collaudo_suite.checklist.data", "map.xlsx")



XLSX_NS = {
    "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "rel": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "pkgrel": "http://schemas.openxmlformats.org/package/2006/relationships",
}


def _xlsx_col_to_index(cell_ref: str) -> int:
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    index = 0
    for char in letters:
        index = index * 26 + (ord(char) - ord("A") + 1)
    return max(0, index - 1)


def _xlsx_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    try:
        data = zf.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    root = ET.fromstring(data)
    values: list[str] = []
    for si in root.findall("main:si", XLSX_NS):
        texts = [node.text or "" for node in si.findall(".//main:t", XLSX_NS)]
        values.append("".join(texts))
    return values


def _xlsx_sheet_path(zf: zipfile.ZipFile, preferred_name: str = "Data") -> str:
    workbook = ET.fromstring(zf.read("xl/workbook.xml"))
    rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rel_by_id: dict[str, str] = {}
    for rel in rels.findall("pkgrel:Relationship", XLSX_NS):
        rel_id = rel.attrib.get("Id", "")
        target = rel.attrib.get("Target", "")
        if rel_id and target:
            clean_target = target.lstrip("/")
            rel_by_id[rel_id] = clean_target if clean_target.startswith("xl/") else "xl/" + clean_target

    first_path = ""
    for sheet in workbook.findall("main:sheets/main:sheet", XLSX_NS):
        name = sheet.attrib.get("name", "")
        rel_id = sheet.attrib.get(f"{{{XLSX_NS['rel']}}}id", "")
        target = rel_by_id.get(rel_id, "")
        if target and not first_path:
            first_path = target
        if target and name.casefold() == preferred_name.casefold():
            return target
    if first_path:
        return first_path
    raise ValueError("Nessun foglio leggibile trovato nel file XLSX MAP.")


def _xlsx_cell_raw_text(cell: ET.Element, shared_strings: Sequence[str]) -> str:
    cell_type = cell.attrib.get("t", "")
    if cell_type == "inlineStr":
        texts = [node.text or "" for node in cell.findall(".//main:t", XLSX_NS)]
        raw_val = "".join(texts)
    else:
        value_node = cell.find("main:v", XLSX_NS)
        if value_node is None or value_node.text is None:
            return ""
        raw = value_node.text
        if cell_type == "s":
            try:
                raw_val = shared_strings[int(raw)]
            except (ValueError, IndexError):
                return ""
        else:
            raw_val = raw
    cleaned = str(raw_val).replace("\xa0", " ").replace("\u200b", " ").replace("\r", "\n")
    return WHITESPACE_RE.sub(" ", cleaned).strip()


def _read_xlsx_rows(path: str | Path, *, sheet_name: str = "Data") -> list[list[str]]:
    """Read XLSX values preserving real 1-based Excel row positions."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    if path.suffix.lower() != ".xlsx":
        raise ValueError(f"Formato non supportato: {path.suffix}. Usa file .xlsx")

    with zipfile.ZipFile(path) as zf:
        shared_strings = _xlsx_shared_strings(zf)
        sheet_path = _xlsx_sheet_path(zf, sheet_name)
        root = ET.fromstring(zf.read(sheet_path))
        rows: list[list[str]] = []
        for row in root.findall("main:sheetData/main:row", XLSX_NS):
            row_ref = row.attrib.get("r", "")
            target_row_idx = (int(row_ref) - 1) if row_ref.isdigit() and int(row_ref) >= 1 else len(rows)
            while len(rows) < target_row_idx:
                rows.append([])
            values: list[str] = []
            for cell in row.findall("main:c", XLSX_NS):
                ref = cell.attrib.get("r", "")
                col_idx = _xlsx_col_to_index(ref) if ref else len(values)
                while len(values) <= col_idx:
                    values.append("")
                values[col_idx] = _xlsx_cell_raw_text(cell, shared_strings)
            while values and values[-1] == "":
                values.pop()
            if target_row_idx < len(rows):
                rows[target_row_idx] = values
            else:
                rows.append(values)
        return rows


def _word_key(text: str) -> str:
    return "_".join(re.findall(r"\w+", str(text or "").casefold()))


def _find_header_index_any(
    headers: Sequence[str],
    candidates: Sequence[str],
    *,
    exclude_words: Sequence[str] = (),
) -> int | None:
    """Find a column index using exact priority first, then whole-word phrase matching."""
    norm_headers = [_norm_key(h) for h in headers]
    word_headers = [_word_key(h) for h in headers]
    excluded = {w.casefold() for w in exclude_words}

    # Pass 1: corrispondenza esatta normalizzata per priorità dei candidati
    for candidate in candidates:
        cand_norm = _norm_key(candidate)
        if not cand_norm:
            continue
        for idx, key in enumerate(norm_headers):
            if key and key == cand_norm:
                return idx

    # Pass 2: corrispondenza su parole intere (evita Sottotitolo->Titolo, Testato->Stato)
    for candidate in candidates:
        cand_words = _word_key(candidate)
        if not cand_words:
            continue
        pattern = re.compile(rf"(?:^|_){re.escape(cand_words)}(?:_|$)")
        for idx, wkey in enumerate(word_headers):
            if not wkey:
                continue
            tokens = set(wkey.split("_"))
            if excluded and (tokens & excluded):
                continue
            if pattern.search(wkey):
                return idx
    return None


MAP_DATE_HEADER_GROUPS: tuple[tuple[str, ...], ...] = (
    (
        "Last modify",
        "Last modified",
        "Last modification",
        "LastModify",
        "Data ultima modifica",
        "Ultima modifica",
        "Data modifica",
        "Modified date",
        "Modification date",
        "Update date",
        "Updated at",
    ),
    (
        "Ticket date",
        "Data ticket",
        "Creation date",
        "Created date",
        "Created at",
        "Data creazione",
        "Data apertura",
        "Open date",
    ),
    ("Date", "Data"),
)


def _find_map_date_index(headers: Sequence[str]) -> int | None:
    """Locate the most meaningful MAP date column using ordered aliases.

    Last-modification fields are preferred because the MAP export and TicketV2
    terminology normally expose the most recent ticket activity through those
    columns. Generic Date/Data is used only as a final fallback.
    """
    normalized_headers = [_norm_key(header) for header in headers]
    for group_index, aliases in enumerate(MAP_DATE_HEADER_GROUPS):
        normalized_aliases = [_norm_key(alias) for alias in aliases]
        for idx, key in enumerate(normalized_headers):
            if not key:
                continue
            if any(key == alias for alias in normalized_aliases):
                return idx

        # Do not use substring matching for the generic Date/Data fallback:
        # headers such as "Data Module" are not ticket dates.
        if group_index == len(MAP_DATE_HEADER_GROUPS) - 1:
            continue
        for idx, key in enumerate(normalized_headers):
            if not key:
                continue
            if any(alias and (alias in key or key in alias) for alias in normalized_aliases):
                return idx
    return None


def _subtract_calendar_months(reference: date, months: int) -> date:
    """Subtract whole calendar months, clamping the day to the target month."""
    if months < 0:
        raise ValueError("Il numero di mesi non puo essere negativo.")
    absolute_month = reference.year * 12 + (reference.month - 1) - months
    year, zero_based_month = divmod(absolute_month, 12)
    month = zero_based_month + 1
    day = min(reference.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _coerce_reference_date(value: date | datetime | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError as exc:
        raise ValueError(f"Data di collaudo non valida: {text}") from exc


def _coerce_map_date(value: object, *, workbook_epoch: datetime | None = None) -> date | None:
    """Convert typical Excel/string date values to ``date``.

    Numeric Excel serials are supported when the workbook epoch is available.
    Invalid or empty values return ``None`` and are excluded by an active period
    filter rather than being silently treated as recent.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            from openpyxl.utils.datetime import from_excel
            converted = from_excel(value, epoch=workbook_epoch) if workbook_epoch is not None else from_excel(value)
            return converted.date() if isinstance(converted, datetime) else converted
        except Exception:
            return None

    text = str(value).strip()
    if not text:
        return None
    text = re.sub(r"\s+", " ", text)
    for fmt in (
        "%d/%m/%Y",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%Y-%m-%d",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%d-%m-%Y",
        "%d.%m.%Y",
        "%m/%d/%Y",
    ):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def map_period_bounds(reference_date: date | datetime | str, months_back: int) -> tuple[date, date]:
    """Return inclusive lower/upper dates for the selected MAP period."""
    reference = _coerce_reference_date(reference_date)
    if reference is None:
        raise ValueError("La data di collaudo e obbligatoria per il filtro temporale MAP.")
    months = int(months_back)
    if months not in {1, 3, 6, 12}:
        raise ValueError("Periodo MAP non valido. Sono ammessi 1, 3, 6 o 12 mesi.")
    return _subtract_calendar_months(reference, months), reference


def _find_map_header_row(rows: Sequence[Sequence[str]]) -> tuple[int, int, int, int | None]:
    """Return row/title/code/ticket column indices for a MAP workbook.

    Accepts common English headers and Italian exports such as
    'Numero Ticket', 'Titolo' and 'Commessa S Codice commerciale'.
    """
    for row_idx, headers in enumerate(rows[:25]):
        title_idx = _find_header_index_any(headers, ("Title", "Titolo"))
        code_idx = _find_header_index_any(
            headers,
            (
                "Commercial code",
                "Codice commerciale",
                "Commessa S Codice commerciale",
                "Commessa Codice commerciale",
            ),
        )
        ticket_idx = _find_header_index_any(
            headers,
            ("Ticket Number", "Numero Ticket", "N Ticket", "Ticket"),
            exclude_words=("status", "stato", "date", "data"),
        )
        if title_idx is not None and code_idx is not None:
            return row_idx, title_idx, code_idx, ticket_idx
    raise ValueError(
        "Nel file MAP non trovo le colonne richieste. Servono almeno 'Title/Titolo' e "
        "'Commercial code/Codice commerciale'. La colonna ticket e' opzionale ma consigliata."
    )


def _row_value(row: Sequence[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return str(row[index]).strip()


@lru_cache(maxsize=8)
def _cached_xlsx_rows(path_text: str, mtime_ns: int, size: int) -> tuple[tuple[str, ...], ...]:
    """Cache MAP workbook rows while invalidating when the XLSX file changes."""
    del mtime_ns, size
    return tuple(tuple(row) for row in _read_xlsx_rows(path_text, sheet_name="Data"))


def _xlsx_rows_for_path(path: Path) -> list[list[str]]:
    """Read MAP workbook rows through a cache keyed by path and file signature."""
    stat = path.stat()
    return [list(row) for row in _cached_xlsx_rows(str(path.resolve()), stat.st_mtime_ns, stat.st_size)]


def _map_filter_matches(commercial_code: str, title: str, ticket_number: str, filter_text: str) -> bool:
    """Return True when a MAP row matches the selected commercial-code filter.

    Primary rule: Commercial code contains the filter text.
    An empty filter means all MAP rows with a Title are eligible.
    """
    normalized_filter = _norm_key(filter_text)
    if not normalized_filter:
        return True

    normalized_code = _norm_key(commercial_code)
    # Main requested behavior: allow the selected code anywhere in the value.
    return normalized_filter in normalized_code


def _sanitize_ticket_url(url: str) -> str:
    candidate = str(url or "").strip()
    if not candidate:
        return ""
    parsed = urllib.parse.urlparse(candidate)
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return candidate
    return ""


def build_ticket_url(ticket_number: str) -> str:
    """Build the direct ticket URL from a ticket number.

    The MAP may contain a numeric value, ``Ticket_12345`` or text with spaces.
    Only the final ticket identifier is appended to the known ticket route.
    """
    value = str(ticket_number or "").strip()
    if not value:
        return ""
    if value.lower().startswith("ticket_"):
        value = value[7:].strip()
    value = re.sub(r"\s+", "", value)
    if not value:
        return ""
    return f"{TICKET_BASE_URL}{value}"


def ticket_desc_sort_key(ticket_number: str) -> tuple[int, int, str]:
    """Return a stable key for displaying ticket identifiers in descending order.

    Numeric identifiers are ordered by their final number, so ``Ticket_100`` is
    correctly placed before ``Ticket_99``. Empty values remain at the end.
    """
    value = str(ticket_number or "").strip()
    if not value:
        return (0, -1, "")
    matches = re.findall(r"\d+", value)
    if matches:
        return (2, int(matches[-1]), value.casefold())
    return (1, -1, value.casefold())


@lru_cache(maxsize=8)
def _cached_map_row_metadata(
    path_text: str,
    mtime_ns: int,
    size: int,
    header_row_idx: int,
    ticket_idx: int | None,
    date_idx: int | None,
) -> tuple[tuple[tuple[int, str], ...], tuple[tuple[int, date], ...]]:
    """Legge e mette in cache hyperlink ticket e date MAP in una sola scansione."""
    del mtime_ns, size
    from openpyxl import load_workbook

    workbook = load_workbook(path_text, read_only=False, data_only=False)
    eval_workbook = None
    try:
        matched_sheet = next((s for s in workbook.sheetnames if s.casefold() == "data"), None)
        sheet = workbook[matched_sheet] if matched_sheet is not None else workbook.active
        eval_sheet = None
        workbook_epoch = getattr(workbook, "epoch", None)
        links: dict[int, str] = {}
        dates: dict[int, date] = {}

        for excel_row in range(header_row_idx + 2, sheet.max_row + 1):
            if ticket_idx is not None:
                ticket_cell = sheet.cell(row=excel_row, column=ticket_idx + 1)
                target = ""
                if ticket_cell.hyperlink and ticket_cell.hyperlink.target:
                    target = str(ticket_cell.hyperlink.target).strip()
                elif isinstance(ticket_cell.value, str):
                    match = re.match(r'^=HYPERLINK\(\s*["\']([^"\']+)["\']', ticket_cell.value, re.IGNORECASE)
                    if match:
                        target = match.group(1).strip()
                safe_target = _sanitize_ticket_url(target)
                if safe_target:
                    links[excel_row] = safe_target

            if date_idx is not None:
                raw_date = sheet.cell(row=excel_row, column=date_idx + 1).value
                if isinstance(raw_date, str) and raw_date.startswith("="):
                    if eval_workbook is None:
                        eval_workbook = load_workbook(path_text, read_only=True, data_only=True)
                        eval_name = next((s for s in eval_workbook.sheetnames if s.casefold() == "data"), None)
                        eval_sheet = eval_workbook[eval_name] if eval_name is not None else eval_workbook.active
                    if eval_sheet is not None:
                        raw_date = eval_sheet.cell(row=excel_row, column=date_idx + 1).value
                parsed = _coerce_map_date(raw_date, workbook_epoch=workbook_epoch)
                if parsed is not None:
                    dates[excel_row] = parsed

        return tuple(links.items()), tuple(dates.items())
    finally:
        if eval_workbook is not None:
            eval_workbook.close()
        workbook.close()


def _map_row_metadata(
    path: Path,
    header_row_idx: int,
    ticket_idx: int | None,
    date_idx: int | None,
    *,
    require_dates: bool,
) -> tuple[dict[int, str], dict[int, date]]:
    """Read ticket hyperlinks and MAP dates in a single cached workbook pass."""
    if ticket_idx is None and date_idx is None:
        return {}, {}

    try:
        stat = path.stat()
        cached_links, cached_dates = _cached_map_row_metadata(
            str(path.resolve()),
            stat.st_mtime_ns,
            stat.st_size,
            header_row_idx,
            ticket_idx,
            date_idx,
        )
        return dict(cached_links), dict(cached_dates)
    except Exception as exc:
        if require_dates:
            raise ValueError(f"Non riesco a leggere le date dal file MAP: {path.name}") from exc
        return {}, {}


def extract_map_items_from_xlsx(
    path: str | Path,
    filter_text: str = "",
    *,
    source_label: str | None = None,
    reference_date: date | datetime | str | None = None,
    months_back: int | None = None,
) -> list[ChecklistItem]:
    """Extract MAP rows from the summary workbook.

    - Checklist text: Title/Titolo column.
    - Ticket number: Ticket Number/Numero Ticket column, when present.
    - Main filter: Commercial code/Codice commerciale contains ``filter_text``.
    - Empty filter: use all rows with a valid Title.
    - Commercial-code filter: the normalized Commercial code contains ``filter_text``.
    - Optional period filter: include only rows dated between ``reference_date - months_back``
      and the reference date, both inclusive.
    """
    path = Path(path)
    rows = _xlsx_rows_for_path(path)
    if not rows:
        return []

    header_row_idx, title_idx, code_idx, ticket_idx = _find_map_header_row(rows)
    headers = rows[header_row_idx]
    status_idx = _find_header_index_any(headers, ("Status", "Stato", "Ticket status", "Stato ticket"))
    date_idx = _find_map_date_index(headers)

    period_start: date | None = None
    period_end: date | None = None
    if months_back is not None:
        period_start, period_end = map_period_bounds(reference_date, int(months_back))
        if date_idx is None:
            raise ValueError(
                "Nel file MAP non trovo una colonna data utilizzabile per il filtro temporale. "
                "Sono riconosciuti, ad esempio: Last Modify, Last Modified, Data ultima modifica, "
                "Created Date, Data ticket o Data."
            )

    ticket_links, row_dates = _map_row_metadata(
        path,
        header_row_idx,
        ticket_idx,
        date_idx if months_back is not None else None,
        require_dates=months_back is not None,
    )
    if months_back is not None and not row_dates:
        raise ValueError(
            "La colonna data del file MAP e stata riconosciuta, ma non contiene date valide. "
            "Verifica il formato delle date nel foglio Data."
        )

    label = source_label or Path(path).name
    result: list[ChecklistItem] = []
    seen: set[str] = set()
    for excel_row, row in enumerate(rows[header_row_idx + 1:], start=header_row_idx + 2):
        title = clean_text(_row_value(row, title_idx))
        commercial_code = _row_value(row, code_idx)
        ticket_number = _row_value(row, ticket_idx)
        if status_idx is not None and _map_status_is_rejected(_row_value(row, status_idx)):
            continue
        if not title:
            continue
        if period_start is not None and period_end is not None:
            row_date = row_dates.get(excel_row)
            if row_date is None or row_date < period_start or row_date > period_end:
                continue
        if not _map_filter_matches(commercial_code, title, ticket_number, filter_text):
            continue
        key = _norm_key(f"{ticket_number} {title}")
        if key in seen:
            continue
        seen.add(key)
        ticket_url = ticket_links.get(excel_row, "") or build_ticket_url(ticket_number)
        result.append(ChecklistItem(text=title, source=label, kind="", ticket_number=ticket_number, ticket_url=ticket_url))

    return result

def load_map_items_for_filter(
    path: str | Path,
    filter_text: str = "",
    *,
    reference_date: date | datetime | str | None = None,
    months_back: int | None = None,
) -> list[ChecklistItem]:
    """Load MAP titles using Commercial-code and optional temporal filters."""
    path = Path(path)
    return extract_map_items_from_xlsx(
        path,
        filter_text,
        source_label=path.name,
        reference_date=reference_date,
        months_back=months_back,
    )


def _commercial_code_family(value: object) -> str:
    """Derive a selectable machine family from a commercial code."""
    code = re.sub(r"[\s_-]+", "", str(value or "")).upper()
    if not code:
        return ""
    for model in NUMERIC_MAP_FILTER_FAMILIES:
        if code.startswith(model):
            return model
    if code.startswith("NC"):
        match = re.match(r"NC\d{1,3}", code)
        if match:
            return match.group(0)
    match = re.match(r"[A-Z]+", code)
    return match.group(0) if match else code


DISCOVERED_MAP_FILTER_FAMILIES: tuple[str, ...] = (
    "AGCALRG", "APC", "APLE", "BL", "BLAS", "BLL", "BTD", "CALS", "CALSPA", "CALSS",
    "CARCOMIX", "CAZ", "CC", "CF", "CGA", "CGATRASP", "COMBI", "CPP", "CSP", "CSSF",
    "CTL", "CTV", "CTX", "DISTPONDNAV", "DJTR", "DTR", "DVL", "EVONIX", "EW", "FCPD",
    "FCPFD", "FFBIOQ", "FLN", "FTR", "FUEGOX", "GAVL", "GENYA", "GESTFORMLAP", "GESTSW",
    "GEVBLMJ", "GHIBLI", "ILK", "IMAGE", "IMPBLAUXSM", "IMPBLBELT", "IMPBLCAZZ", "IMPBLDTR",
    "IMPBLFORM", "IMPBLKRSCSJ", "IMPBLMESC", "IMPBLRFFS", "IMPBLSTAS", "IMPBLSTASCM",
    "IMPBLSTASSJ", "IMPLLFFBIOR", "IMPNAV", "IPMO", "JOT", "JOTLGS", "JOTRG", "KCP", "KFG",
    "KFM", "KFT", "KG", "KGP", "KILNCHR", "KLGSM", "KM", "KMM", "KR", "KREOS", "KREOSJ",
    "KREOSSJ", "LUXOR", "LVB", "MASTERGEVNC", "MD", "MFISD", "MSL", "MSLC", "MSLCSR", "MXW",
    "NC", "NSC", "NTDISPF", "NTDISPFJ", "NTFIS", "NTL", "NTTIK", "P", "PGFA", "PGFS",
    "PLOTTERCHR", "PRF", "PROP", "PSCSJ", "PSL", "RG", "ROBOEDGE", "ROYCORN", "ROYCUT",
    "ROYINTEGREX", "ROYMIXSJ", "SAP", "SHARPWIREB", "SKYNET", "SMARTFLEXA", "SNC", "SNCDRILL",
    "SNCFLEX", "SNCHURA", "SPEEDX", "ST", "STA", "STETA", "STPC", "TN", "TNCS", "TNFIS",
    "TNFISLB", "TNFISP", "TNR", "TRAPIMPAA", "TRIMT", "TRINITY", "VIPER", "VVMB", "WM", "WME",
    "WMEE", "WMF", "WMFE", "WMGE", "WMHE", "WMME", "WMR", "WMRE", "WP", "XATURN", "XBC",
    "XBCT", "XBL", "XFCPD", "XNC", "XNTFIS", "XNTTIK", "XROYCUT", "XTNR", "XUSDF", "XXATURN",
    "WM600", "WM800", "WM1000", "WM1300", "WM1500", "WP0300", "NC1200", "NC300", "NC400", "NC5",
    "YADA",
)

NUMERIC_MAP_FILTER_FAMILIES: tuple[str, ...] = (
    "NC1200", "NC300", "NC400", "NC5", "WP0300",
    "WM600", "WM800", "WM1000", "WM1300", "WM1500",
)

MANUAL_MAP_FILTER_FAMILIES: tuple[str, ...] = ("EAGLE",)


def available_map_filters(path: str | Path | None = None) -> list[str]:
    """Return machine families found in a MAP workbook.

    Numeric serials are removed from the visible choices, except for the meaningful NC300 family.
    The editable GUI field still accepts one-off codes or any other prefix.
    """
    defaults = [
        "NC300", "GENYA", "TRINITY", "EVONIX",
        *[
            family for family in DISCOVERED_MAP_FILTER_FAMILIES
            if re.fullmatch(r"[A-Z]+", family) or family in NUMERIC_MAP_FILTER_FAMILIES
        ],
        *NUMERIC_MAP_FILTER_FAMILIES,
        *MANUAL_MAP_FILTER_FAMILIES,
    ]
    if path is None:
        return ["Tutti", *sorted(set(defaults))]
    try:
        rows = _xlsx_rows_for_path(Path(path))
        header_row_idx, _, code_idx, _ = _find_map_header_row(rows)
        counts: dict[str, int] = {}
        for row in rows[header_row_idx + 1:]:
            family = _commercial_code_family(_row_value(row, code_idx))
            if family:
                counts[family] = counts.get(family, 0) + 1
        families = sorted(
            family for family in counts
            if re.fullmatch(r"[A-Z]+", family) or family in NUMERIC_MAP_FILTER_FAMILIES
        )
        return ["Tutti", *sorted(set(defaults).union(families))]
    except Exception:
        return ["Tutti", *sorted(set(defaults))]


def sample_items_from_pool(
    pool: Sequence[ChecklistItem],
    count: int,
    *,
    kind: str,
    exclude_items: Sequence[ChecklistItem] = (),
    seed: int | None = None,
    label: str = "elementi",
) -> tuple[list[ChecklistItem], list[str]]:
    """Pick random items from a pool and assign a final kind label."""
    warnings: list[str] = []
    pick_count = max(0, int(count))
    if pick_count == 0:
        return [], warnings

    excluded = {_norm_key(item.text) for item in exclude_items}
    available = [item for item in pool if _norm_key(item.text) not in excluded]
    if pick_count > len(available):
        warnings.append(
            f"Richiesti {pick_count} {label}, ma disponibili solo {len(available)} elementi utili. Uso tutti quelli disponibili."
        )
        pick_count = len(available)

    rng = random.Random(seed)
    picked = rng.sample(list(available), pick_count) if pick_count else []
    return [ChecklistItem(i.text, i.source, kind, ticket_number=i.ticket_number, ticket_url=i.ticket_url) for i in picked], warnings


def _record_fields(record: ChecklistRecord | ChecklistItem) -> ChecklistRecord:
    if isinstance(record, ChecklistRecord):
        return record
    return ChecklistRecord(
        record.text,
        record.source,
        record.kind,
        ticket_number=record.ticket_number,
        ticket_url=record.ticket_url,
        structured=record.structured,
        risk_bucket=record.risk_bucket,
        validation_status=record.validation_status,
        origin_kind=record.origin_kind,
    )


def _pass_text(result: str, target: str) -> str:
    return "X" if result.casefold().strip() == target.casefold().strip() else ""


def _header_value(header_info: Mapping[str, str] | None, key: str) -> str:
    return str((header_info or {}).get(key, "")).strip()


def _kind_section_label(kind: str) -> str:
    labels = {
        "SICUREZZA": "CONTROLLI OBBLIGATORI DI SICUREZZA",
        "MAP": "SEGNALAZIONI MAP",
        "ANALYZER": "CONTROLLI IMPORTATI DA ANALYZER",
    }
    return labels.get(kind, kind.upper() if kind else "ALTRI CONTROLLI")


def _pdf_paragraph(text: str, style):
    from reportlab.platypus import Paragraph

    parts = str(text).split("<br/>")
    safe = "<br/>".join(xml_escape(part).replace("\n", "<br/>") for part in parts)
    return Paragraph(safe, style)


def _pdf_ticket_paragraph(ticket_number: str, ticket_url: str, style):
    from reportlab.platypus import Paragraph

    label = str(ticket_number or "").strip()
    safe_url = _sanitize_ticket_url(ticket_url)
    if label and safe_url:
        href = xml_escape(safe_url, {'"': "&quot;"})
        return Paragraph(f'<link href="{href}" color="#1D4ED8"><u>{xml_escape(label)}</u></link>', style)
    return _pdf_paragraph(label, style)


_PDF_FONT_LOCK = threading.Lock()


def _register_checklist_pdf_fonts() -> tuple[str, str]:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    candidates = [
        (Path("C:/Windows/Fonts/arial.ttf"), Path("C:/Windows/Fonts/arialbd.ttf")),
        (
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        ),
    ]
    with _PDF_FONT_LOCK:
        for regular, bold in candidates:
            if regular.is_file() and bold.is_file():
                if "ChecklistSans" not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont("ChecklistSans", str(regular)))
                    pdfmetrics.registerFont(TTFont("ChecklistSans-Bold", str(bold)))
                return "ChecklistSans", "ChecklistSans-Bold"
    return "Helvetica", "Helvetica-Bold"


def export_pdf(
    items: Sequence[ChecklistRecord | ChecklistItem],
    output_path: str | Path,
    *,
    title: str = "Check list di collaudo",
    source_random: str = "",
    header_info: Mapping[str, str] | None = None,
    seed: int | None = None,
    sampling_audit: Mapping[str, Any] | None = None,
) -> Path:
    """Export a printable PDF. Pass / No pass cells are filled from the GUI state."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as pdf_canvas
    from reportlab.platypus import SimpleDocTemplate, Spacer, Table, TableStyle

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    font_reg, font_bold = _register_checklist_pdf_fonts()
    commessa = _header_value(header_info, "numero_commessa") or _header_value(header_info, "tipo_macchina")

    class _ChecklistNumberedCanvas(pdf_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_page_states = []

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total_pages = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self._draw_footer(total_pages)
                super().showPage()
            super().save()

        def _draw_footer(self, page_count: int) -> None:
            self.saveState()
            self.setStrokeColor(colors.HexColor("#CBD5E1"))
            self.line(10 * mm, 9.5 * mm, 287 * mm, 9.5 * mm)
            self.setFont(font_reg, 7.2)
            self.setFillColor(colors.HexColor("#475569"))
            left_note = f"{title} | Commessa: {commessa}" if commessa else title
            self.drawString(10 * mm, 5.5 * mm, left_note)
            self.drawRightString(287 * mm, 5.5 * mm, f"Pag. {self._pageNumber} di {page_count}")
            self.restoreState()

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=landscape(A4),
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=11 * mm,
        bottomMargin=13 * mm,
        title=title,
        author="Collaudo Suite",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ChecklistTitle",
        parent=styles["Title"],
        fontName=font_bold,
        fontSize=15,
        leading=18,
        textColor=colors.HexColor("#1E3A5F"),
        alignment=TA_CENTER,
        spaceAfter=5,
    )
    meta_style = ParagraphStyle(
        "ChecklistMeta",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=8,
        leading=10.5,
        textColor=colors.HexColor("#334155"),
        alignment=TA_LEFT,
        spaceAfter=4,
    )
    header_style = ParagraphStyle(
        "ChecklistHeader",
        parent=styles["Normal"],
        fontName=font_bold,
        fontSize=7.6,
        leading=9.2,
        textColor=colors.white,
        alignment=TA_CENTER,
    )
    section_style = ParagraphStyle(
        "ChecklistSection",
        parent=styles["Normal"],
        fontName=font_bold,
        fontSize=8.0,
        leading=9.8,
        textColor=colors.HexColor("#1E3A5F"),
        alignment=TA_LEFT,
    )
    cell_style = ParagraphStyle(
        "ChecklistCell",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=7.4,
        leading=9.0,
        textColor=colors.HexColor("#1E293B"),
        alignment=TA_LEFT,
    )
    center_style = ParagraphStyle(
        "ChecklistCenter",
        parent=cell_style,
        alignment=TA_CENTER,
        fontName=font_bold,
    )

    header_data = [
        [
            _pdf_paragraph("Collaudatore", header_style),
            _pdf_paragraph("Reparto", header_style),
            _pdf_paragraph("Data", header_style),
            _pdf_paragraph("Numero Commessa", header_style),
        ],
        [
            _pdf_paragraph(_header_value(header_info, "collaudatore"), cell_style),
            _pdf_paragraph(_header_value(header_info, "reparto"), cell_style),
            _pdf_paragraph(_header_value(header_info, "data"), center_style),
            _pdf_paragraph(commessa, cell_style),
        ],
    ]
    header_table = Table(header_data, colWidths=[70 * mm, 60 * mm, 35 * mm, 110 * mm])
    header_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
        ("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#F8FAFC")),
        ("GRID", (0, 0), (-1, -1), 0.45, colors.HexColor("#94A3B8")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
    ]))

    records = [_record_fields(item_obj) for item_obj in items]
    total_count = len(records)
    pass_count = sum(1 for r in records if r.result.casefold().strip() == "pass")
    nopass_count = sum(1 for r in records if r.result.casefold().strip() == "no pass")
    pending_count = total_count - pass_count - nopass_count

    summary_bar = Table(
        [[
            _pdf_paragraph(f"Controlli totali: {total_count}", cell_style),
            _pdf_paragraph(f"Pass: {pass_count}", cell_style),
            _pdf_paragraph(f"No pass: {nopass_count}", cell_style),
            _pdf_paragraph(f"Da compilare: {pending_count}", cell_style),
        ]],
        colWidths=[68.75 * mm] * 4,
    )
    summary_bar.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#F1F5F9")),
        ("BACKGROUND", (1, 0), (1, 0), colors.HexColor("#DCFCE7")),
        ("BACKGROUND", (2, 0), (2, 0), colors.HexColor("#FEE2E2") if nopass_count else colors.HexColor("#F1F5F9")),
        ("BACKGROUND", (3, 0), (3, 0), colors.HexColor("#FEF3C7") if pending_count else colors.HexColor("#F1F5F9")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))

    meta_lines = [f"Generata il: {datetime.now().strftime('%d/%m/%Y %H:%M')}"]
    if source_random:
        meta_lines.append(f"Sorgente random: {source_random}")
    effective_seed = seed if seed is not None else (sampling_audit.get("seed") if isinstance(sampling_audit, Mapping) else None)
    if effective_seed is not None:
        meta_lines.append(f"Seed casuale: {effective_seed}")
    if isinstance(sampling_audit, Mapping) and sampling_audit:
        ds_ver = str(sampling_audit.get("dataset_version", "") or "").strip()
        mode_lbl = str(sampling_audit.get("mode", "") or "").strip()
        if mode_lbl:
            meta_lines.append(f"Campionamento: {mode_lbl}")
        if ds_ver:
            meta_lines.append(f"Dataset: {ds_ver}")
        filters = sampling_audit.get("filters")
        if isinstance(filters, Mapping) and filters:
            f_txt = ", ".join(f"{k}={v}" for k, v in filters.items() if v not in ("", None))
            if f_txt:
                meta_lines.append(f"Filtri: {f_txt}")
        pop = sampling_audit.get("population")
        if isinstance(pop, Mapping) and pop:
            meta_lines.append(
                f"Popolazione MAP: {pop.get('eligible_pool_size', 0)}/{pop.get('total_rows_read', 0)} "
                f"(Obb:{pop.get('mandatory_included', 0)}, Crit:{pop.get('critical_selected', 0)}, "
                f"Ric:{pop.get('recurrent_selected', 0)}, Rec:{pop.get('recent_selected', 0)}, "
                f"Cas:{pop.get('random_selected', 0)})"
            )
    meta_lines.append("Gli esiti Pass / No pass e le note riflettono la compilazione nella suite.")

    data = [[
        _pdf_paragraph("N.", header_style),
        _pdf_paragraph("Tipo", header_style),
        _pdf_paragraph("Ticket", header_style),
        _pdf_paragraph("Controllo", header_style),
        _pdf_paragraph("Pass", header_style),
        _pdf_paragraph("No pass", header_style),
        _pdf_paragraph("Note", header_style),
    ]]
    extra_style_commands = []
    last_kind = None
    display_idx = 1
    for item in records:
        if item.kind != last_kind:
            section_row_index = len(data)
            data.append([
                _pdf_paragraph(_kind_section_label(item.kind), section_style),
                "", "", "", "", "", "",
            ])
            extra_style_commands.extend([
                ("SPAN", (0, section_row_index), (-1, section_row_index)),
                ("BACKGROUND", (0, section_row_index), (-1, section_row_index), colors.HexColor("#E2E8F0")),
                ("ALIGN", (0, section_row_index), (-1, section_row_index), "LEFT"),
            ])
            last_kind = item.kind
        row_index = len(data)
        pass_mark = _pass_text(item.result, "Pass")
        nopass_mark = _pass_text(item.result, "No pass")
        control_display = item.text
        if isinstance(item.structured, Mapping) and item.structured:
            extra_lines: list[str] = []
            cid = str(item.structured.get("control_id", "") or "").strip()
            how_txt = str(item.structured.get("how_method", "") or "").strip()
            tol_txt = str(item.structured.get("tolerance", "") or "").strip()
            proc_txt = str(item.structured.get("reference_procedure", "") or "").strip()
            rev_txt = str(item.structured.get("reference_revision", "") or "").strip()
            val_txt = str(item.validation_status or item.structured.get("validation_status", "") or "").strip()
            if cid:
                control_display = f"[{cid}] {control_display}"
            if item.risk_bucket:
                extra_lines.append(f"Origine selezione: {item.risk_bucket}")
            if how_txt:
                extra_lines.append(f"HOW: {how_txt}")
            if tol_txt:
                extra_lines.append(f"Tolleranza: {tol_txt}")
            if proc_txt:
                ref_full = f"{proc_txt} (Rev. {rev_txt})" if rev_txt and rev_txt != proc_txt else proc_txt
                extra_lines.append(f"Procedura: {ref_full}")
            if val_txt:
                extra_lines.append(f"Stato: {val_txt}")
            if extra_lines:
                control_display = control_display + "\n" + " | ".join(extra_lines)

        data.append([
            _pdf_paragraph(str(display_idx), center_style),
            _pdf_paragraph(item.kind, center_style),
            _pdf_ticket_paragraph(item.ticket_number, item.ticket_url, center_style),
            _pdf_paragraph(control_display, cell_style),
            _pdf_paragraph(pass_mark, center_style),
            _pdf_paragraph(nopass_mark, center_style),
            _pdf_paragraph(item.note, cell_style),
        ])
        if display_idx % 2 == 0:
            extra_style_commands.append(("BACKGROUND", (0, row_index), (-1, row_index), colors.HexColor("#F8FAFC")))
        if pass_mark:
            extra_style_commands.append(("BACKGROUND", (4, row_index), (4, row_index), colors.HexColor("#DCFCE7")))
            extra_style_commands.append(("TEXTCOLOR", (4, row_index), (4, row_index), colors.HexColor("#166534")))
        if nopass_mark:
            extra_style_commands.append(("BACKGROUND", (5, row_index), (5, row_index), colors.HexColor("#FEE2E2")))
            extra_style_commands.append(("TEXTCOLOR", (5, row_index), (5, row_index), colors.HexColor("#991B1B")))
        display_idx += 1

    table = Table(
        data,
        colWidths=[9 * mm, 17 * mm, 20 * mm, 139 * mm, 18 * mm, 22 * mm, 50 * mm],
        repeatRows=1,
        splitByRow=True,
    )
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
        ("GRID", (0, 0), (-1, -1), 0.45, colors.HexColor("#94A3B8")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (0, 0), (2, -1), "CENTER"),
        ("ALIGN", (4, 0), (5, -1), "CENTER"),
        ("FONTSIZE", (0, 0), (-1, -1), 7.2),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
        *extra_style_commands,
    ]))

    sign_table = Table(
        [[
            _pdf_paragraph("Esito complessivo collaudo:  [ ] Conforme   [ ] Conforme con riserve   [ ] Non conforme", cell_style),
            _pdf_paragraph("Firma collaudatore: ________________________________", cell_style),
        ]],
        colWidths=[165 * mm, 110 * mm],
    )
    sign_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
        ("GRID", (0, 0), (-1, -1), 0.45, colors.HexColor("#94A3B8")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))

    story = [
        _pdf_paragraph(title, title_style),
        header_table,
        Spacer(1, 2 * mm),
        summary_bar,
        Spacer(1, 1.5 * mm),
        _pdf_paragraph(" | ".join(meta_lines), meta_style),
        Spacer(1, 1.5 * mm),
        table,
        Spacer(1, 3 * mm),
        sign_table,
    ]

    doc.build(story, canvasmaker=_ChecklistNumberedCanvas)
    return output_path
