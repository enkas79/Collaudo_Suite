from __future__ import annotations

import csv
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .analyzer.excel_utils import sanitize_spreadsheet_value


@dataclass(slots=True)
class ExternalControl:
    control: str
    original: str = ""
    machine: str = ""
    category: str = ""
    ticket: str = ""
    occurrences: int = 1
    latest_date: str = ""
    source: str = "Analyzer"
    structured: dict[str, Any] = field(default_factory=dict)

    def normalized_key(self) -> str:
        return re.sub(r"\W+", "", self.control.casefold())

    def source_label(self) -> str:
        parts = [self.source.strip() or "Analyzer"]
        if self.machine.strip():
            parts.append(self.machine.strip())
        if self.category.strip():
            parts.append(self.category.strip())
        if self.occurrences > 1:
            parts.append(f"{self.occurrences} occorrenze")
        return " | ".join(parts)


STANDARD_COLUMNS = [
    "CONTROLLO",
    "ANOMALIA_ORIGINALE",
    "MACCHINA",
    "CATEGORIA",
    "TICKET",
    "OCCORRENZE",
    "DATA_PIU_RECENTE",
    "ORIGINE",
]

ALIASES = {
    "control": {
        "controllo", "control", "test", "descrizione controllo", "controllo da eseguire",
        "title", "titolo", "azione", "azione di controllo",
    },
    "original": {
        "anomalia originale", "anomalia", "originale", "descrizione anomalia",
        "concetto principale del gruppo", "testo trovato", "testo originale",
    },
    "machine": {"macchina", "machine", "tipo macchina", "commercial code", "codice commerciale"},
    "category": {"categoria", "category", "gruppo", "tipologia", "famiglia"},
    "ticket": {"ticket", "ticket number", "numero ticket", "n ticket", "nr ticket"},
    "occurrences": {"occorrenze", "numero di occorrenze", "frequency", "frequenza", "n occorrenze"},
    "latest_date": {"data piu recente", "data più recente", "latest date", "data"},
    "source": {"origine", "source", "sorgente"},
}


def _norm_header(value: object) -> str:
    text = str(value or "").strip().casefold()
    text = text.replace("_", " ")
    text = re.sub(r"\s+", " ", text)
    return text


def _field_for_header(header: object) -> str | None:
    normalized = _norm_header(header)
    for field_name, aliases in ALIASES.items():
        if normalized in aliases:
            return field_name
    return None


_ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _clean_xlsx_text(value: str) -> str:
    return str(sanitize_spreadsheet_value(_ILLEGAL_XML_RE.sub("", value)))


def _to_int(value: object, default: int = 1) -> int:
    try:
        if value is None or str(value).strip() == "":
            return default
        return max(1, int(float(str(value).replace(",", "."))))
    except (TypeError, ValueError, OverflowError):
        return default


def _control_from_mapping(mapping: dict[str, object]) -> ExternalControl | None:
    control = str(mapping.get("control", "") or "").strip()
    original = str(mapping.get("original", "") or "").strip()
    if not control:
        control = original
    if not control:
        return None
    raw_structured = mapping.get("structured")
    structured = dict(raw_structured) if isinstance(raw_structured, Mapping) else {}
    return ExternalControl(
        control=control,
        original=original,
        machine=str(mapping.get("machine", "") or "").strip(),
        category=str(mapping.get("category", "") or "").strip(),
        ticket=str(mapping.get("ticket", "") or "").strip(),
        occurrences=_to_int(mapping.get("occurrences", 1)),
        latest_date=str(mapping.get("latest_date", "") or "").strip(),
        source=str(mapping.get("source", "Analyzer") or "Analyzer").strip() or "Analyzer",
        structured=structured,
    )


def deduplicate_controls(controls: Iterable[ExternalControl]) -> list[ExternalControl]:
    result: list[ExternalControl] = []
    seen: set[str] = set()
    for control in controls:
        key = control.normalized_key()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(control)
    return result


def export_controls_xlsx(controls: Sequence[ExternalControl], path: str | Path) -> Path:
    target = Path(path)
    if target.suffix.lower() != ".xlsx":
        target = target.with_suffix(".xlsx")
    target.parent.mkdir(parents=True, exist_ok=True)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Controlli"
    sheet.append(STANDARD_COLUMNS)

    for control in controls:
        sheet.append([
            _clean_xlsx_text(control.control),
            _clean_xlsx_text(control.original),
            _clean_xlsx_text(control.machine),
            _clean_xlsx_text(control.category),
            _clean_xlsx_text(control.ticket),
            control.occurrences,
            _clean_xlsx_text(control.latest_date),
            _clean_xlsx_text(control.source),
        ])

    header_fill = PatternFill("solid", fgColor="D9EAF7")
    header_font = Font(bold=True)
    header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for cell in sheet[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_align

    widths = [60, 60, 20, 24, 18, 14, 20, 24]
    for idx, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(idx)].width = width
    body_align = Alignment(vertical="top", wrap_text=True)
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = body_align
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions

    structured_controls = [c for c in controls if c.structured]
    if structured_controls:
        det = workbook.create_sheet("Dettaglio_Strutturato")
        det_headers = [
            "ID_CONTROLLO", "TITOLO", "MACCHINA_CONFIG", "COMPONENTE", "ANOMALIA_ORIGINE",
            "WHAT", "WHY", "WHO", "WHEN", "WHERE", "HOW", "CONDIZIONI_PROVA",
            "STRUMENTAZIONE", "UNITA_MISURA", "CRITERIO_ACCETTAZIONE", "TOLLERANZA",
            "EVIDENZA_RICHIESTA", "PROCEDURA_RIFERIMENTO", "REVISIONE_DOC",
            "CRITICITA", "STATO_VALIDAZIONE", "ORIGINE_DATO",
        ]
        det.append(det_headers)
        for cell in det[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
        for c in structured_controls:
            s = c.structured
            det.append([
                _clean_xlsx_text(str(s.get("control_id", ""))),
                _clean_xlsx_text(str(s.get("title", c.control))),
                _clean_xlsx_text(str(s.get("machine_config", c.machine))),
                _clean_xlsx_text(str(s.get("component", ""))),
                _clean_xlsx_text(str(s.get("origin_anomaly", c.original))),
                _clean_xlsx_text(str(s.get("what_check", c.control))),
                _clean_xlsx_text(str(s.get("why_check", ""))),
                _clean_xlsx_text(str(s.get("who_role", ""))),
                _clean_xlsx_text(str(s.get("when_phase", ""))),
                _clean_xlsx_text(str(s.get("where_location", ""))),
                _clean_xlsx_text(str(s.get("how_method", ""))),
                _clean_xlsx_text(str(s.get("test_conditions", ""))),
                _clean_xlsx_text(str(s.get("instrumentation", ""))),
                _clean_xlsx_text(str(s.get("unit_of_measure", ""))),
                _clean_xlsx_text(str(s.get("acceptance_criteria", ""))),
                _clean_xlsx_text(str(s.get("tolerance", ""))),
                _clean_xlsx_text(str(s.get("required_evidence", ""))),
                _clean_xlsx_text(str(s.get("reference_procedure", ""))),
                _clean_xlsx_text(str(s.get("reference_revision", ""))),
                _clean_xlsx_text(str(s.get("criticality", ""))),
                _clean_xlsx_text(str(s.get("validation_status", ""))),
                _clean_xlsx_text(str(s.get("origin_kind", ""))),
            ])
        for col_idx in range(1, len(det_headers) + 1):
            det.column_dimensions[get_column_letter(col_idx)].width = 28
        det.freeze_panes = "A2"

    instructions = workbook.create_sheet("Istruzioni")
    instructions["A1"] = "Formato di scambio controlli - Collaudo Suite"
    instructions["A1"].font = Font(bold=True, size=14)
    instructions["A3"] = "La colonna CONTROLLO è l'unica obbligatoria. Le altre colonne servono per tracciabilità e filtri."
    instructions["A5"] = "Il file può essere importato dalla sezione Checklist > Controlli Analyzer."
    instructions.column_dimensions["A"].width = 110
    instructions["A3"].alignment = Alignment(wrap_text=True)
    instructions["A5"].alignment = Alignment(wrap_text=True)

    workbook.save(target)
    return target


def export_controls_json(controls: Sequence[ExternalControl], path: str | Path) -> Path:
    target = Path(path)
    if target.suffix.lower() != ".json":
        target = target.with_suffix(".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps({"format": "collaudo-suite-controls-1", "controls": [asdict(c) for c in controls]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return target


def import_controls(path: str | Path) -> list[ExternalControl]:
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        return _import_xlsx(source)
    if suffix == ".csv":
        return _import_csv(source)
    if suffix == ".json":
        return _import_json(source)
    raise ValueError("Formato non supportato. Usa Excel .xlsx, CSV o JSON.")


_STRUCTURED_DETAIL_HEADERS: dict[str, str] = {
    "id controllo": "control_id",
    "titolo": "title",
    "macchina config": "machine_config",
    "componente": "component",
    "anomalia origine": "origin_anomaly",
    "what": "what_check",
    "why": "why_check",
    "who": "who_role",
    "when": "when_phase",
    "where": "where_location",
    "how": "how_method",
    "condizioni prova": "test_conditions",
    "strumentazione": "instrumentation",
    "unita misura": "unit_of_measure",
    "criterio accettazione": "acceptance_criteria",
    "tolleranza": "tolerance",
    "evidenza richiesta": "required_evidence",
    "procedura riferimento": "reference_procedure",
    "revisione doc": "reference_revision",
    "criticita": "criticality",
    "stato validazione": "validation_status",
    "origine dato": "origin_kind",
}


def _attach_structured_details(controls: list[ExternalControl], det_rows: Sequence[Sequence[object]]) -> None:
    if not det_rows or not controls:
        return
    header_idx: int | None = None
    col_map: dict[int, str] = {}
    for idx, row in enumerate(det_rows[:10]):
        candidate: dict[int, str] = {}
        for col, val in enumerate(row):
            mapped = _STRUCTURED_DETAIL_HEADERS.get(_norm_header(val))
            if mapped:
                candidate[col] = mapped
        if "what_check" in candidate.values() or "control_id" in candidate.values():
            header_idx = idx
            col_map = candidate
            break
    if header_idx is None:
        return

    parsed_rows: list[dict[str, Any]] = []
    for row in det_rows[header_idx + 1:]:
        item: dict[str, Any] = {}
        for col, key in col_map.items():
            raw = row[col] if col < len(row) else ""
            text = str(raw or "").strip()
            if text:
                item[key] = text
        if item:
            parsed_rows.append(item)

    if not parsed_rows:
        return

    by_what: dict[str, dict[str, Any]] = {}
    by_origin: dict[str, dict[str, Any]] = {}
    for item in parsed_rows:
        w_key = re.sub(r"\W+", "", str(item.get("what_check", "")).casefold())
        if w_key and w_key not in by_what:
            by_what[w_key] = item
        o_key = re.sub(r"\W+", "", str(item.get("origin_anomaly", "")).casefold())
        if o_key and o_key not in by_origin:
            by_origin[o_key] = item

    for idx, ctrl in enumerate(controls):
        matched = by_what.get(ctrl.normalized_key())
        if matched is None and ctrl.original:
            matched = by_origin.get(re.sub(r"\W+", "", ctrl.original.casefold()))
        if matched is None and len(parsed_rows) == len(controls):
            matched = parsed_rows[idx]
        if matched:
            ctrl.structured = dict(matched)


def _import_xlsx(path: Path) -> list[ExternalControl]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if not workbook.sheetnames:
            return []
        sheet = workbook["Controlli"] if "Controlli" in workbook.sheetnames else workbook[workbook.sheetnames[0]]
        rows = list(sheet.iter_rows(values_only=True))
        det_rows = (
            list(workbook["Dettaglio_Strutturato"].iter_rows(values_only=True))
            if "Dettaglio_Strutturato" in workbook.sheetnames
            else []
        )
    finally:
        workbook.close()
    controls = _controls_from_rows(rows)
    if det_rows and controls:
        _attach_structured_details(controls, det_rows)
    return controls


def _import_csv(path: Path) -> list[ExternalControl]:
    raw_bytes = path.read_bytes()
    text: str | None = None
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw_bytes.decode("utf-8", errors="replace")

    sample = text[:4096]
    lines = text.splitlines()
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
        rows = list(csv.reader(lines, dialect))
    except csv.Error:
        rows = list(csv.reader(lines, delimiter=";"))
    return _controls_from_rows(rows)


def _import_json(path: Path) -> list[ExternalControl]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        rows = raw.get("controls", raw.get("items", []))
    else:
        rows = raw
    controls: list[ExternalControl] = []
    if not isinstance(rows, list):
        raise ValueError("Il file JSON non contiene una lista di controlli.")
    for row in rows:
        if not isinstance(row, dict):
            continue
        mapping: dict[str, object] = {}
        for key, value in row.items():
            field = _field_for_header(key) or key
            mapping[field] = value
        control = _control_from_mapping(mapping)
        if control:
            controls.append(control)
    return deduplicate_controls(controls)


def _controls_from_rows(rows: Sequence[Sequence[object]]) -> list[ExternalControl]:
    if not rows:
        return []

    header_index = None
    field_by_col: dict[int, str] = {}
    for idx, row in enumerate(rows[:30]):
        candidate: dict[int, str] = {}
        for col, value in enumerate(row):
            field = _field_for_header(value)
            if field:
                candidate[col] = field
        if "control" in candidate.values() or "original" in candidate.values():
            header_index = idx
            field_by_col = candidate
            break

    if header_index is None:
        # Fallback: first non-empty column is interpreted as control text.
        controls = []
        for row in rows:
            value = next((str(v).strip() for v in row if v is not None and str(v).strip()), "")
            if value:
                controls.append(ExternalControl(control=value, source=path_source_label("Importazione")))
        return deduplicate_controls(controls)

    controls: list[ExternalControl] = []
    for row in rows[header_index + 1:]:
        mapping: dict[str, object] = {}
        for col, field in field_by_col.items():
            mapping[field] = row[col] if col < len(row) else ""
        control = _control_from_mapping(mapping)
        if control:
            controls.append(control)
    return deduplicate_controls(controls)


def path_source_label(value: str) -> str:
    return str(value).strip() or "Importazione"
